"""Uploading with rclone: copy, verify and reachability."""

import json
import subprocess
from pathlib import Path

from . import UserError
from .config import join, remote_root

# One line of statistics now and then: readable on screen and in a log file
QUIET_STATS = ["--stats-one-line", "--stats", "15s", "--stats-log-level", "NOTICE"]
LIVE_STATS = ["-P"]


def target_for(source, destination):
    """Where a source ends up: a folder keeps its name under the destination."""
    source = Path(source)
    return join(destination, source.name) if source.is_dir() else destination


def is_inside(destination, directory):
    """True if a local destination is, or is within, the given directory."""
    if remote_root(destination) is not None:
        return False
    target, directory = Path(destination).resolve(), Path(directory).resolve()
    return target == directory or directory in target.parents


def _start(args):
    try:
        return subprocess.Popen(["rclone", *args], stdin=subprocess.DEVNULL)
    except OSError as error:
        raise UserError(f"can't run rclone: {error}") from error


def _only(files_from):
    """Limit a folder to the files named in a list, one per line."""
    return ["--files-from-raw", str(files_from)] if files_from else []


def start_copy(source, destination, stats=QUIET_STATS, files_from=None):
    source = Path(source).resolve()  # absolute, so a ':' isn't read as a remote
    return _start(["copy", str(source), target_for(source, destination),
                   *_only(files_from), *stats])


def start_verify(source, destination, files_from=None):
    """Check that everything in the source is at the destination with its size."""
    source = Path(source).resolve()
    return _start(["check", str(source), target_for(source, destination),
                   *_only(files_from), "--one-way", "--size-only"])


def list_sizes(folder):
    """{path: size} for the files already in a destination folder."""
    try:
        result = subprocess.run(
            ["rclone", "lsjson", "-R", "--files-only", folder],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300,
        )
        if result.returncode == 3:  # no such folder yet
            return {}
        if result.returncode == 0:
            return {entry["Path"]: entry["Size"] for entry in json.loads(result.stdout)}
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise UserError(f"can't list {folder}: {error}") from error
    raise UserError(f"can't list {folder}: {result.stderr.strip()[-300:]}")


def check_reachable(destination):
    """Fail now rather than after a long download. Local paths aren't checked."""
    root = remote_root(destination)
    if root is None:
        return
    try:
        result = subprocess.run(
            ["rclone", "lsd", root], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise UserError(f"can't check {root} with rclone: {error}") from error
    if result.returncode != 0:
        raise UserError(
            f"can't reach {root} (if the login has expired, run 'rclone config' and edit it)"
        )
