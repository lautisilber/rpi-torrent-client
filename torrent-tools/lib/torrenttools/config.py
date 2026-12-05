"""Install locations, config.ini and upload destinations."""

import configparser
import os
import re
from dataclasses import dataclass
from pathlib import Path

from . import UserError

# <install dir>/lib/torrenttools/config.py
INSTALL_DIR = Path(__file__).resolve().parents[2]
CONFIG_PATH = INSTALL_DIR / "config.ini"
RUN_DIR = INSTALL_DIR / "run"
LOG_DIR = INSTALL_DIR / "logs"

# "name:" or ":backend:" at the start of an rclone destination
_REMOTE = re.compile(r"^(:?[^/:]+:)")


@dataclass
class Config:
    destination: str = ""
    poll_seconds: float = 15.0


def load(path=CONFIG_PATH):
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(path)
        config = Config(
            destination=parser.get("upload", "destination", fallback="").strip(),
            poll_seconds=parser.getfloat("upload", "poll_seconds", fallback=15.0),
        )
    except (configparser.Error, ValueError) as error:
        raise UserError(f"can't read {path}: {error}") from error
    if config.poll_seconds <= 0:
        raise UserError(f"poll_seconds in {path} must be more than 0")
    return config


def remote_root(destination):
    """The remote part of a destination ("name:"), or None for a local path."""
    match = _REMOTE.match(destination)
    return match.group(1) if match else None


def destination_for(config, override=None, folder=None):
    """The destination for one run: --to or config.ini, plus the subfolder."""
    destination = override or config.destination
    if not destination:
        raise UserError(f"no destination: set one in {CONFIG_PATH} or use --to")
    if remote_root(destination) is None and not os.path.isabs(destination):
        # rclone would silently treat this as a folder relative to where you are
        raise UserError(
            f"'{destination}' is neither a remote nor an absolute path "
            f"(did you mean '{destination}:'?)"
        )
    return join(destination, folder)


def join(destination, folder):
    folder = (folder or "").strip("/")
    if not folder:
        return destination
    if destination.endswith((":", "/")):
        return destination + folder
    return f"{destination}/{folder}"
