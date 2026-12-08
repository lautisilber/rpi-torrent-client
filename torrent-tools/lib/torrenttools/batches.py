"""Taking a torrent that is too big for the disk a few files at a time."""

import json
import os
import re
import shutil
from pathlib import Path

from .config import RUN_DIR

_DIGITS = re.compile(r"(\d+)")


def relative(file):
    """A file's path inside its torrent's folder."""
    return file.name.split("/", 1)[-1]


def name_order(file):
    """Sort key that puts episode 2 before episode 10."""
    return [int(part) if part.isdigit() else part.lower()
            for part in _DIGITS.split(file.name)]


def disk_used(download_dir, files):
    """Space these files take now, counting what is only reserved for them."""
    total = 0
    for file in files:
        for suffix in ("", ".part"):
            try:
                total += os.stat(Path(download_dir) / (file.name + suffix)).st_blocks * 512
            except OSError:
                pass
    return total


def free_space(directory):
    try:
        return shutil.disk_usage(directory).free
    except OSError:
        return float("inf")  # can't tell: behave as if there is room


def choose(remaining, count, spare, download_dir):
    """The next files to download: up to count of them, as many as fit."""
    batch, needed = [], 0
    for file in remaining[:count]:
        needed += max(file.size - disk_used(download_dir, [file]), 0)
        if needed > spare:
            break
        batch.append(file)
    return batch


class PlanStore:
    """Which files a batched torrent is to deliver, kept until all are uploaded.

    Without this, a second run would find only the last batch selected and
    take that for everything that was wanted.
    """

    def __init__(self, directory=None):
        self.directory = (directory or RUN_DIR) / "batches"

    def _path(self, torrent_hash, kind="json"):
        return self.directory / f"{torrent_hash}.{kind}"

    def load(self, torrent_hash):
        try:
            return json.loads(self._path(torrent_hash).read_text())
        except (OSError, ValueError):
            return None

    def save(self, torrent_hash, indices):
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path(torrent_hash).write_text(json.dumps(indices))

    def write_list(self, torrent_hash, names):
        """A file naming what to upload, for rclone."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self._path(torrent_hash, "files")
        path.write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
        return path

    def forget(self, torrent_hash):
        for kind in ("json", "files"):
            self._path(torrent_hash, kind).unlink(missing_ok=True)
