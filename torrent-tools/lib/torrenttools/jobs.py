"""Background runs.

A job is an ordinary torrent-manager run in its own session, writing to a log.
It holds a file lock for as long as it lives, which is how we know it is alive
(a process id alone could be reused by something else after a reboot).
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
import time

from . import UserError
from .config import LOG_DIR, RUN_DIR

# set in a job's environment, so that its -b doesn't start yet another job
JOB_VARIABLE = "TORRENT_TOOLS_JOB"


def inside_job():
    return JOB_VARIABLE in os.environ


def start(script, arguments):
    """Run 'script arguments...' in the background. Returns (job id, log path)."""
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    job, lock = _new_job()
    log_path = LOG_DIR / f"{job}.log"
    with open(log_path, "ab") as log_file:
        process = subprocess.Popen(
            [sys.executable, script, *arguments],
            stdin=subprocess.DEVNULL, stdout=log_file, stderr=subprocess.STDOUT,
            start_new_session=True,  # survives the SSH connection closing
            pass_fds=[lock.fileno()],  # the job inherits, and so keeps, the lock
            env={**os.environ, "PYTHONUNBUFFERED": "1", JOB_VARIABLE: job},
        )
    lock.close()
    record = {"pid": process.pid, "started": time.strftime("%Y-%m-%d %H:%M:%S"),
              "command": " ".join(arguments)}
    (RUN_DIR / f"{job}.json").write_text(json.dumps(record))
    return job, log_path


def _new_job():
    """Reserve an unused job id and return it with its lock file, locked."""
    base = time.strftime("%m%d-%H%M%S")
    job, number = base, 1
    while True:
        try:
            lock = open(RUN_DIR / f"{job}.lock", "x")
            break
        except FileExistsError:
            number += 1
            job = f"{base}-{number}"
    fcntl.flock(lock, fcntl.LOCK_EX)
    return job, lock


def is_running(job):
    try:
        with open(RUN_DIR / f"{job}.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except FileNotFoundError:
        return False
    return False


def _record(job):
    try:
        return json.loads((RUN_DIR / f"{job}.json").read_text())
    except (OSError, ValueError):
        raise UserError(f"no such job: {job}") from None


def _last_line(path):
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, path.stat().st_size - 2000))
            lines = handle.read().decode(errors="replace").strip().splitlines()
    except OSError:
        return ""
    return lines[-1] if lines else ""


def describe():
    """A listing of all jobs, oldest first."""
    names = sorted(path.stem for path in RUN_DIR.glob("*.json"))
    if not names:
        return "No background jobs."
    lines = []
    for job in names:
        record = _record(job)
        log_path = LOG_DIR / f"{job}.log"
        state = "running" if is_running(job) else "ended"
        lines.append(f"{job}  {state}  started {record['started']}")
        lines.append(f"    command: {record['command']}")
        lines.append(f"    log:     {log_path}")
        lines.append(f"    last:    {_last_line(log_path)}")
    return "\n".join(lines)


def stop(job, timeout=240.0):  # it may be switching the VPN back
    """Interrupt a job and its rclone. Torrents are left in Transmission."""
    if os.sep in job:
        raise UserError(f"no such job: {job}")
    record = _record(job)
    if not is_running(job):
        raise UserError(f"job {job} is not running")
    os.killpg(record["pid"], signal.SIGTERM)  # the job leads its own group
    deadline = time.monotonic() + timeout
    while is_running(job):
        if time.monotonic() > deadline:
            raise UserError(f"job {job} hasn't stopped yet; check 'torrent-manager jobs'")
        time.sleep(0.2)
