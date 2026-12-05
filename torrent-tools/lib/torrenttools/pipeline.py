"""The one engine that adds, waits for, uploads and deletes torrents.

'wait' runs only the waiting stage; 'fetch' runs every stage for one item;
'magnet-queue' is the same run with many items. A single loop moves each item
through these states:

    downloading -> ready -> uploading -> verifying -> removing -> done

Downloads and uploads normally overlap. With a VPN switch they take turns.
"""

import fcntl
import sys
import time

from . import UserError, rclone, transmission
from .config import RUN_DIR
from .transmission import TransmissionConnectError, TransmissionError

MISSES_BEFORE_REMOVED = 3  # the list can be incomplete just after a restart
UPLOAD_STATES = ("uploading", "verifying")
ACTIVE_STATES = ("downloading", "ready", *UPLOAD_STATES, "removing")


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
                 clock=time.monotonic, sleep=time.sleep):
        """items: an iterator of Item. It may yield None for "nothing right now"
        and produce more later, which is how lines appended to a list are seen.
        destination None means stop after downloading.
        switch is an already connected vpn.VpnSwitch, or None to leave the VPN be.
        """
        self.daemon = daemon
        self.source = iter(items) if isinstance(items, (list, tuple)) else items
        self.destination = destination
        self.delete = delete
        self.parallel = parallel
        self.poll = poll
        self.switch = switch
        self.lock = lock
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
            exhausted = self._fill()
            if self._in("downloading") and self.clock() >= self.next_poll:
                self.next_poll = self.clock() + self.poll
                self._check_downloads()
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
                item.hash = self.daemon.add(item.source)  # may raise "not running"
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
            log(f"    {transmission.progress_line(torrent)}")
            if transmission.has_local_error(torrent):
                self._fail(item, "local error, giving up")
            elif transmission.is_complete(torrent):
                item.path = transmission.content_path(torrent)
                if self.destination is None:
                    self._finish(item)
                elif item.path.exists():
                    item.state = "ready"
                else:
                    log(f"    waiting for {item.path} to appear")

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
            log(f"==> Upload verified, deleting the torrent and its files: {item.name}")
            item.state = "removing"
        else:
            self._finish(item)

    def _start_step(self, item, state, start):
        try:
            process = start(item.path, self.destination)
        except UserError as error:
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
                self._finish(item)

    def _finish(self, item):
        item.state = "done"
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
