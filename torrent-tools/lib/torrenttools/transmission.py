"""Everything that talks to Transmission, and how its answers are read."""

import re
import time
from pathlib import Path

from transmission_rpc import (Client, TransmissionConnectError, TransmissionError,
                              TransmissionTimeoutError)

from . import UserError

__all__ = ["Transmission", "TransmissionConnectError", "TransmissionError"]

FIELDS = [
    "id", "hashString", "name", "downloadDir", "metadataPercentComplete",
    "sizeWhenDone", "leftUntilDone", "percentDone", "rateDownload", "rateUpload",
    "peersConnected", "status", "error", "errorString", "uploadRatio", "eta",
    "downloadLimit", "downloadLimited",
]

# A new magnet link is held to this speed until its file list is known, so that
# little arrives before we have decided which files to download
HOLD_KBPS = 50

_HASH = re.compile(r"[0-9a-f]{40}")
_URL_PREFIXES = ("magnet:", "http://", "https://")


def parse_ref(text):
    """A torrent reference typed by the user: a numeric id or a 40-digit hash."""
    text = text.strip().lower()
    if text.isdigit():
        return int(text)
    if _HASH.fullmatch(text):
        return text
    raise UserError(f"not a torrent id or hash: {text}")


def parse_item(text):
    """Something to add: a .torrent file (as a Path) or a magnet link or URL."""
    try:
        if Path(text).is_file():
            return Path(text)  # a Path makes the library send the file's contents
    except OSError:
        pass  # a magnet link can be too long to be a file name
    if text.startswith(_URL_PREFIXES):
        return text
    raise UserError(f"not a file, magnet link or URL: {text}")


class Transmission:
    """A connection that is made when first needed and remade after a restart.

    Every method raises TransmissionConnectError when the daemon isn't there.
    """

    def __init__(self, client_factory=Client):
        self._factory = client_factory
        self._client = None

    def _call(self, method, *args, **kwargs):
        try:
            if self._client is None:
                self._client = self._factory(timeout=30)
            return getattr(self._client, method)(*args, **kwargs)
        except TransmissionConnectError:
            self._client = None
            raise

    def ping(self):
        self._call("get_session")

    def is_alive(self):
        """False only if nothing is there. A slow or unhappy daemon counts."""
        try:
            self.ping()
        except TransmissionTimeoutError:
            return True
        except TransmissionConnectError:
            return False
        except TransmissionError:
            return True
        return True

    def wait_until_answering(self, seconds, while_waiting=lambda: None):
        """Retry for a while. while_waiting runs after each failed attempt."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.ping()
                return True
            except TransmissionConnectError:
                if time.monotonic() > deadline:
                    return False
            while_waiting()
            time.sleep(min(3, seconds / 10))

    def add(self, text, hold=False):
        """Add an item (or pick up one already there), start it, return its hash.

        With hold, nothing much is downloaded until release() is called.
        """
        item = parse_item(text)
        try:
            added = self._call("add_torrent", item, paused=True if hold else None)
        except (OSError, ValueError) as error:
            raise UserError(f"can't read {text}: {error}") from error
        torrent_hash = added.hash_string
        if hold:
            if self.find(torrent_hash).metadata_percent_complete == 1:
                return torrent_hash  # the file list is known: stay as we are
            # a magnet link has to run to get its file list
            self._call("change_torrent", torrent_hash,
                       download_limit=HOLD_KBPS, download_limited=True)
        self._call("start_torrent", torrent_hash)  # it may be an old, paused one
        return torrent_hash

    def release(self, torrent_hash):
        """Let a held torrent download at full speed."""
        torrent = self.find(torrent_hash)
        if torrent.download_limited and torrent.download_limit == HOLD_KBPS:
            self._call("change_torrent", torrent_hash, download_limited=False)
        self._call("start_torrent", torrent_hash)

    def stop(self, torrent_hash):
        self._call("stop_torrent", torrent_hash)

    def files(self, torrent_hash):
        """The files in a torrent, in the order their numbers refer to."""
        found = self._call("get_torrents", [torrent_hash], arguments=[
            "id", "hashString", "files", "priorities", "wanted"])
        if not found:
            raise UserError(f"no torrent with hash {torrent_hash}")
        return found[0].get_files()

    def select(self, torrent_hash, wanted, total):
        """Download only these file numbers out of total."""
        unwanted = sorted(set(range(total)) - set(wanted))
        # None, not []: Transmission reads an empty list as "every file"
        self._call("change_torrent", torrent_hash,
                   files_wanted=sorted(wanted) or None, files_unwanted=unwanted or None)

    def all(self):
        return self._call("get_torrents", arguments=FIELDS)

    def lookup(self, refs):
        """The torrents that exist among these ids or hashes."""
        refs = list(refs)
        if not refs:
            return []  # the library reads an empty list as "every torrent"
        return self._call("get_torrents", refs, arguments=FIELDS)

    def find(self, ref):
        """One torrent, or a UserError if there is no such torrent."""
        found = self.lookup([ref])
        if not found:
            raise UserError(f"no torrent with id or hash {ref}")
        return found[0]

    def remove(self, torrent_hash):
        """Remove one torrent and its downloaded files."""
        if not torrent_hash:
            raise ValueError("remove needs a hash")  # empty could mean "all"
        self._call("remove_torrent", [torrent_hash], delete_data=True)


# --- reading a torrent's state ------------------------------------------------

def is_complete(torrent):
    # a magnet link has no size until its metadata has arrived
    return (
        torrent.metadata_percent_complete == 1
        and torrent.size_when_done > 0
        and torrent.left_until_done == 0
    )


def has_local_error(torrent):
    # 3 is a problem on this machine, such as a full disk; 1 and 2 are trackers
    return torrent.error == 3


def content_path(torrent):
    return Path(torrent.download_dir) / torrent.name


# --- formatting ----------------------------------------------------------------

def format_size(count):
    for unit in ("B", "kB", "MB", "GB"):
        if count < 1000:
            return f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
        count /= 1000
    return f"{count:.1f} TB"


def format_done(torrent):
    if torrent.metadata_percent_complete < 1:
        return "metadata"
    return f"{int(torrent.percent_done * 100)}%"


def format_state(torrent):
    state = str(torrent.status)
    if torrent.error:
        state += f" [!! {' '.join(torrent.error_string.split())}]"
    return state


def progress_line(torrent):
    done = format_done(torrent)
    if done == "metadata":
        done = "fetching metadata"
    paused = " (paused)" if torrent.status == "stopped" else ""
    error = f"  [!! {' '.join(torrent.error_string.split())}]" if torrent.error else ""
    return (
        f"{torrent.name}: {done}, {torrent.rate_download // 1000} kB/s, "
        f"{torrent.peers_connected} peers{paused}{error}"
    )


def status_table(torrents):
    row = "{:>5}  {:>8}  {:>9}  {:>10}  {:>8}  {:>5}  {}"
    lines = [row.format("ID", "Done", "Size", "Down kB/s", "Up kB/s", "Peers", "Name / status")]
    for t in torrents:
        lines.append(row.format(
            t.id, format_done(t), format_size(t.size_when_done),
            t.rate_download // 1000, t.rate_upload // 1000, t.peers_connected,
            f"{t.name}  ({format_state(t)})",
        ))
    if not torrents:
        lines.append("  (no torrents)")
    return "\n".join(lines)


def info_text(t):
    eta = t.eta
    rows = [
        ("Name", t.name),
        ("Id", t.id),
        ("Hash", t.hash_string),
        ("Status", format_state(t)),
        ("Done", format_done(t)),
        ("Size", format_size(t.size_when_done)),
        ("Left", format_size(t.left_until_done)),
        ("Download", f"{t.rate_download // 1000} kB/s"),
        ("Upload", f"{t.rate_upload // 1000} kB/s"),
        ("Peers", t.peers_connected),
        ("Ratio", f"{max(t.ratio, 0):.2f}"),
        ("Time left", eta if eta is not None else "unknown"),
        ("Folder", t.download_dir),
    ]
    return "\n".join(f"{label + ':':<11}{value}" for label, value in rows)
