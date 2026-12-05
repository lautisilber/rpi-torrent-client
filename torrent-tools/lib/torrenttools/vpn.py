"""Taking turns between downloading and uploading (--switch-vpn).

The VPN is up while torrents download and down while results upload. Two rules
hold even without any system-level guard:

  - Transmission is stopped, and seen to be gone, before the VPN goes down.
  - Transmission is only started once the VPN is seen to be up.
"""

import fcntl
import shlex
import subprocess
import time

from . import UserError, rclone
from .config import RUN_DIR
from .pipeline import log

COMMAND_TIMEOUT = 120


def _run(command):
    """Run one configured command. Returns (succeeded, its output).

    It gets its own session, and is allowed to finish if we're interrupted, so
    that Ctrl-C can't leave the network half configured.
    """
    try:
        process = subprocess.Popen(
            shlex.split(command), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace",
            start_new_session=True)
    except (OSError, ValueError, IndexError) as error:  # IndexError: empty command
        return False, str(error)
    try:
        output, _ = process.communicate(timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        return False, "timed out"
    except KeyboardInterrupt:
        process.communicate(timeout=COMMAND_TIMEOUT)
        raise
    return process.returncode == 0, output.strip()


def _require(command):
    succeeded, output = _run(command)
    if not succeeded:
        raise UserError(f"'{command}' failed: {output or 'no output'}")


class VpnSwitch:
    """Use as a context manager: it connects on the way in, and on the way out
    puts the VPN and Transmission back as they were."""

    def __init__(self, commands, daemon, wait=90):
        self.commands = commands  # config.VpnCommands
        self.daemon = daemon
        self.wait = wait
        self.connected = False
        self._lock = None

    # --- the two sides ----------------------------------------------------------

    def connect(self):
        """VPN up, then Transmission running."""
        log("==> VPN on, to download")
        self._vpn(up=True)
        self._start_transmission()
        self.connected = True

    def disconnect(self, destination):
        """Transmission stopped, then VPN down, ready to upload."""
        log("==> VPN off, to upload")
        self._stop_transmission()
        self._vpn(up=False)
        self.connected = False
        self._await_destination(destination)

    # --- context ----------------------------------------------------------------

    def check_free(self):
        """Fail now if another run is already switching the VPN."""
        self._acquire()
        self._release()

    def __enter__(self):
        self._acquire()
        try:
            self.was_up = self._is_up()
            self.was_running = self.daemon.is_alive()
            try:
                self.connect()
            except BaseException:
                self._restore()
                raise
        except BaseException:
            self._release()
            raise
        return self

    def __exit__(self, *exception):
        try:
            self._restore()
        finally:
            self._release()

    def _restore(self):
        log(f"==> Leaving the VPN {'on' if self.was_up else 'off'}, as it was")
        try:
            if self.was_up:
                self._vpn(up=True)
                if self.was_running:
                    self._start_transmission()
                else:
                    self._stop_transmission()
            else:
                self._stop_transmission()
                self._vpn(up=False)
        except UserError as error:
            log(f"!! couldn't put things back: {error}")

    def _acquire(self):
        RUN_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = open(RUN_DIR / "vpn-switch.lock", "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._release()
            raise UserError("another run is already switching the VPN") from None

    def _release(self):
        self._lock.close()

    # --- steps ------------------------------------------------------------------

    def _is_up(self):
        return _run(self.commands.check)[0]

    def _vpn(self, up):
        if self._is_up() == up:
            return
        _require(self.commands.up if up else self.commands.down)
        if self._is_up() != up:
            raise UserError(f"the VPN is still {'down' if up else 'up'} according to "
                            f"'{self.commands.check}'")

    def _start_transmission(self):
        if not self._is_up():
            raise UserError("not starting Transmission: the VPN is down")
        # Asked repeatedly: just after the VPN comes up, systemd may still refuse.
        failure = [""]

        def start():
            succeeded, output = _run(self.commands.start_transmission)
            failure[0] = "" if succeeded else f" ({output})"

        if not self.daemon.wait_until_answering(self.wait, while_waiting=start):
            raise UserError(f"Transmission didn't start{failure[0]}")

    def _stop_transmission(self):
        _require(self.commands.stop_transmission)
        if self.daemon.is_alive():
            raise UserError("Transmission still answers after "
                            f"'{self.commands.stop_transmission}', so the VPN stays up")

    def _await_destination(self, destination):
        """The network and DNS can take a moment to settle after switching."""
        deadline = time.monotonic() + self.wait
        while True:
            try:
                rclone.check_reachable(destination)
                return
            except UserError as error:
                if time.monotonic() > deadline:
                    log(f"!! {error}; trying the upload anyway")
                    return
            time.sleep(3)
