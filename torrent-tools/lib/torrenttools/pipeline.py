"""The one engine that adds, waits for, uploads and deletes torrents.

'wait' runs only the waiting stage; 'fetch' runs every stage for one item;
'magnet-queue' is the same run with many items. A single loop moves each item
through these states:

    downloading -> ready -> uploading -> verifying -> removing -> done

A torrent with several files that doesn't fit on the disk goes round that loop
once per batch of files, passing through "next" to be added again.

Downloads and uploads normally overlap. With a VPN switch they take turns.
"""

import fcntl
import sys
import time
from pathlib import Path

from . import UserError, batches, rclone, transmission
from .config import RUN_DIR, join
from .transmission import TransmissionConnectError, TransmissionError

MISSES_BEFORE_REMOVED = 3  # the list can be incomplete just after a restart
UPLOAD_STATES = ("uploading", "verifying")
ACTIVE_STATES = ("downloading", "ready", *UPLOAD_STATES, "removing", "next")


def log(message):
    if not sys.stderr.isatty():
        message = f"{time.strftime('%H:%M:%S')} {message}"
    print(message, file=sys.stderr, flush=True)


class Item:
    def __init__(self, source=None, torrent_hash=None):
        self.source = source  # text still to be added
        self.hash = torrent_hash
        self.name = source or torrent_hash
        self.state = "downloading" if torrent_hash else "new"
        self.path = None
        self.missing = 0
        self.discard = False  # a repeat that only needs removing again
        self.lock = None
        self.next_log = 0.0
        # used only when a run uploads and deletes
        self.planned = False  # we have decided what to download
        self.retry_at = 0.0
        self.plan = None      # file numbers to deliver, if done in batches
        self.batch = None     # the files being handled now
        self.uploaded = None  # file numbers already at the destination


class TorrentLock:
    """Stops two runs from uploading or deleting the same torrent."""

    def __init__(self, torrent_hash, directory=None):
        directory = (directory or RUN_DIR) / "locks"
        directory.mkdir(parents=True, exist_ok=True)
        self._file = open(directory / f"{torrent_hash}.lock", "w")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._file.close()
            raise UserError("another job is already handling this torrent") from None

    def release(self):
        self._file.close()


class Pipeline:
    def __init__(self, daemon, items, *, destination=None, delete=False,
                 parallel=1, poll=15.0, switch=None, lock=TorrentLock,
                 batch_size=1, keep_free=0, plans=None, free=batches.free_space,
                 clock=time.monotonic, sleep=time.sleep):
        """items: an iterator of Item. It may yield None for "nothing right now"
        and produce more later, which is how lines appended to a list are seen.
        destination None means stop after downloading.
        switch is an already connected vpn.VpnSwitch, or None to leave the VPN be.
        batch_size is how many files at a time to take from a torrent that is
        too big for the disk, leaving keep_free bytes unused.
        """
        self.daemon = daemon
        self.source = iter(items) if isinstance(items, (list, tuple)) else items
        self.destination = destination
        self.delete = delete
        self.parallel = parallel
        self.poll = poll
        self.switch = switch
        self.lock = lock
        # only a run that deletes afterwards can make room by doing batches
        self.batching = destination is not None and delete
        self.batch_size = batch_size
        self.keep_free = keep_free
        self.plans = plans or batches.PlanStore()
        self.free = free
        self.clock = clock
        self.sleep = sleep

        self.items = []        # every item taken from the source
        self.pending = None    # taken, but not yet added
        self.upload = None     # (item, rclone process)
        self.seen_sources = set()
        self.seen_hashes = {}  # hash -> the item that has it
        self.resume_at = 0.0   # when to try Transmission again
        self.next_poll = 0.0

    # --- public ---------------------------------------------------------------

    def run(self):
        """Work until nothing is left. Returns every item, each done or failed."""
        try:
            while True:
                exhausted = self._tick()
                if exhausted and self.pending is None and not self._in(*ACTIVE_STATES):
                    return [i for i in self.items if not i.discard]
                self.sleep(min(1.0, self.poll))
        finally:
            self._close()

    # --- the loop -------------------------------------------------------------

    def _tick(self):
        """Do whatever can be done now. True if the source had nothing more."""
        if self.switch is None:
            self._advance_upload()
        elif not self._take_turns():
            return False
        if self.clock() < self.resume_at:
            return False
        try:
            self._remove()
            self._add_again()
            exhausted = self._fill()
            if self._in("downloading") and self.clock() >= self.next_poll:
                self._check_downloads()
                # look often while a file list is awaited: it should be acted on
                hurry = self.batching and any(
                    not i.planned for i in self._in("downloading"))
                self.next_poll = self.clock() + (min(1.0, self.poll) if hurry else self.poll)
            return exhausted
        except TransmissionConnectError:
            log("    waiting: Transmission isn't answering")
            for item in self._in("downloading"):
                item.missing = 0
            self.resume_at = self.clock() + self.poll
            return False

    def _take_turns(self):
        """Upload with the VPN down; otherwise have it up. True if it is up."""
        if self.upload is not None or self._in("ready"):
            if self.switch.connected:
                self.switch.disconnect(self.destination)
            self._advance_upload()
            return False
        if not self.switch.connected:
            if self.clock() < self.resume_at:
                return False
            try:
                self.switch.connect()
            except UserError as error:  # perhaps a passing network problem
                log(f"!! {error}; trying again")
                self.resume_at = self.clock() + self.poll
                return False
            for item in self._in("downloading"):
                item.missing = 0
            self.next_poll = 0.0
        return True

    def _in(self, *states):
        return [i for i in self.items if i.state in states]

    def _fill(self):
        while (len(self._in("downloading")) < self.parallel
               and len(self._in("ready")) < self.parallel):
            if self.pending is None:
                self.pending = next(self.source, None)
                if self.pending is None:
                    return True
            item = self.pending
            if item.hash:  # already in Transmission: nothing to add
                self.pending = None
                self.items.append(item)
                self.next_poll = 0.0
                continue
            if item.source in self.seen_sources:
                log(f"    listed twice, skipping: {item.source}")
                self.pending = None
                continue
            log(f"==> Adding: {item.source}")
            try:
                item.hash = self._add(item)  # may raise "not running"
            except TransmissionConnectError:
                raise
            except (UserError, TransmissionError) as error:
                self.pending = None
                self.items.append(item)
                self._fail(item, f"add failed: {error}")
                continue
            self.pending = None
            self.seen_sources.add(item.source)
            self.items.append(item)
            self._claim(item)
        return False

    def _add(self, item):
        return self.daemon.add(item.source, hold=self.batching)

    def _add_again(self):
        """Bring back a torrent that has more batches to go."""
        for item in self._in("next"):
            try:
                item.hash = self._add(item)
            except TransmissionConnectError:
                raise  # stays "next" and is tried again
            except (UserError, TransmissionError) as error:
                self._fail(item, f"add failed: {error}")
            else:
                item.state = "downloading"
                self.next_poll = 0.0

    def _claim(self, item):
        """Take responsibility for a newly added torrent."""
        earlier = self.seen_hashes.get(item.hash)
        if earlier is not None:
            log("    same torrent as an earlier entry, skipping")
            if earlier.state == "done" and self.delete:
                item.discard, item.state = True, "removing"  # undo the re-add
            else:
                item.discard, item.state = True, "done"
            return
        self.seen_hashes[item.hash] = item
        if self.destination is not None:
            try:
                item.lock = self.lock(item.hash)
            except UserError as error:
                self._fail(item, str(error))
                return
        item.state = "downloading"
        self.next_poll = 0.0

    def _check_downloads(self):
        downloading = self._in("downloading")
        found = {t.hash_string: t for t in self.daemon.lookup(i.hash for i in downloading)}
        for item in downloading:
            torrent = found.get(item.hash)
            if torrent is None:
                item.missing += 1
                if item.missing >= MISSES_BEFORE_REMOVED:
                    self._fail(item, "the torrent was removed")
                continue
            item.missing = 0
            item.name = torrent.name
            undecided = self.batching and not item.planned
            if undecided and torrent.metadata_percent_complete == 1:
                if self.clock() >= item.retry_at:
                    try:
                        self._plan(item, torrent)
                    except TransmissionConnectError:
                        raise
                    except (UserError, TransmissionError) as error:
                        self._fail(item, f"could not choose its files: {error}")
                continue
            if self.clock() >= item.next_log:
                item.next_log = self.clock() + self.poll
                log(f"    {transmission.progress_line(torrent)}")
            if transmission.has_local_error(torrent):
                self._fail(item, "local error, giving up")
            elif not undecided and transmission.is_complete(torrent):
                item.path = transmission.content_path(torrent)
                if self.destination is None:
                    self._finish(item)
                elif self._arrived(item, torrent):
                    item.state = "ready"
                else:
                    log(f"    waiting for the files in {item.path} to appear")

    def _arrived(self, item, torrent):
        if item.batch is None:
            return item.path.exists()
        # rclone passes over a listed file that isn't there, so look ourselves
        paths = ((Path(torrent.download_dir) / f.name, f.size) for f in item.batch)
        return all(p.is_file() and p.stat().st_size == size for p, size in paths)

    def _plan(self, item, torrent):
        """The file list is known: download all of it, or the next batch."""
        files = self.daemon.files(item.hash)
        folder = torrent.download_dir
        claimed = [i.hash for i in self._in("downloading") if i is not item and i.planned]
        spare = (self.free(folder) - self.keep_free
                 - sum(t.left_until_done for t in self.daemon.lookup(claimed)))

        if item.plan is None:
            item.plan = self.plans.load(item.hash)
        if item.plan is None:
            wanted = [f for f in files if f.selected]
            needed = sum(f.size for f in wanted)
            if needed <= spare + batches.disk_used(folder, files):
                self.daemon.release(item.hash)
                item.planned = True
                return
            if len(files) == 1:
                self._no_room(item, needed, spare)
                return
            item.plan = [f.id for f in wanted if f.size]
            self.plans.save(item.hash, item.plan)
            log(f"==> Too big for the disk ({transmission.format_size(needed)}, "
                f"{transmission.format_size(max(spare, 0))} to spare): "
                f"taking {self.batch_size} file(s) at a time")

        if item.uploaded is None:
            try:
                there = rclone.list_sizes(join(self.destination, torrent.name))
            except UserError as error:
                log(f"!! {error}; trying again")
                item.retry_at = self.clock() + self.poll
                return
            item.uploaded = {i for i in item.plan
                             if there.get(batches.relative(files[i])) == files[i].size}
            if item.uploaded:
                log(f"    {len(item.uploaded)} file(s) are already at the destination")

        remaining = sorted((files[i] for i in item.plan if i not in item.uploaded),
                           key=batches.name_order)
        if not remaining:
            log(f"==> Every file is uploaded, deleting the torrent: {item.name}")
            item.planned, item.state = True, "removing"
            return
        batch = batches.choose(remaining, self.batch_size, spare, folder)
        if not batch:
            self._no_room(item, remaining[0].size, spare)
            return
        self.daemon.select(item.hash, [f.id for f in batch], len(files))
        self.daemon.release(item.hash)
        item.batch, item.planned = batch, True
        first = len(item.plan) - len(remaining) + 1
        numbers = str(first) if len(batch) == 1 else f"{first}-{first + len(batch) - 1}"
        log(f"==> File {numbers} of {len(item.plan)}: "
            f"{', '.join(batches.relative(f) for f in batch)}")

    def _no_room(self, item, needed, spare):
        self.daemon.stop(item.hash)  # or it would carry on and fill the disk
        self._fail(item, f"not enough disk space: {transmission.format_size(needed)} "
                         f"needed, {transmission.format_size(max(spare, 0))} to spare. "
                         "The torrent is paused.")

    def _advance_upload(self):
        if self.upload is None:
            ready = self._in("ready")
            if not ready:
                return
            item = ready[0]
            # uploading onto the download itself would "verify", then delete it
            if rclone.is_inside(rclone.target_for(item.path, self.destination),
                                item.path.parent):
                self._fail(item, "the destination is inside the download folder")
                return
            log(f"==> Uploading: {item.path} -> {self.destination}")
            self._start_step(item, "uploading", rclone.start_copy)
            return

        item, process = self.upload
        code = process.poll()
        if code is None:
            return
        self.upload = None
        if code != 0:
            self._fail(item, "upload failed: the torrent and its files are still here. "
                             "Run the same command again to retry.")
        elif item.state == "uploading":
            self._start_step(item, "verifying", rclone.start_verify)
        elif self.delete:
            if item.batch is None:
                log(f"==> Upload verified, deleting the torrent and its files: {item.name}")
            else:
                item.uploaded.update(f.id for f in item.batch)
                log("==> Upload verified, deleting these files from here")
            item.state = "removing"
        else:
            self._finish(item)

    def _start_step(self, item, state, start):
        try:
            only = {}
            if item.batch is not None:
                only["files_from"] = self.plans.write_list(
                    item.hash, [batches.relative(f) for f in item.batch])
            process = start(item.path, self.destination, **only)
        except (UserError, OSError) as error:
            self._fail(item, str(error))
            return
        item.state = state
        self.upload = (item, process)

    def _remove(self):
        for item in self._in("removing"):
            try:
                self.daemon.remove(item.hash)
            except TransmissionConnectError:
                raise  # stays in "removing" and is tried again
            except TransmissionError as error:
                self._fail(item, f"could not delete: {error}")
            else:
                if item.plan is not None and set(item.plan) - item.uploaded:
                    item.state, item.planned, item.batch = "next", False, None
                else:
                    self._finish(item)

    def _finish(self, item):
        item.state = "done"
        if self.batching:
            self.plans.forget(item.hash)
        self._unlock(item)
        if not item.discard:
            log(f"==> Done: {item.name}")

    def _fail(self, item, reason):
        item.state = "failed"
        self._unlock(item)
        log(f"!! {item.name}: {reason}")

    def _unlock(self, item):
        if item.lock is not None:
            item.lock.release()
            item.lock = None

    def _close(self):
        if self.upload is not None:  # interrupted: don't leave rclone running
            process = self.upload[1]
            if process.poll() is None:
                process.terminate()
                process.wait()
            self.upload = None
        for item in self.items:
            self._unlock(item)


def list_items(handle):
    """Items from an open list file, one per line; blank and # lines skipped.

    Yields None at the end of the file and carries on if lines are appended.
    """
    while True:
        line = handle.readline()
        if not line:
            yield None
            continue
        line = line.strip()
        if line and not line.startswith("#"):
            yield Item(source=line)
