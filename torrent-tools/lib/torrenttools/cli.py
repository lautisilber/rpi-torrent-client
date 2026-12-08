"""Command-line parsing and one small function per command."""

import argparse
import contextlib
import signal
import sys
from pathlib import Path

from . import UserError, batches, config, jobs, rclone, transmission
from .pipeline import Item, Pipeline, list_items, log
from .transmission import Transmission, TransmissionConnectError, TransmissionError
from .vpn import VpnSwitch

DAEMON_WAIT_SECONDS = 90
NOT_ANSWERING = "Transmission isn't answering: is it running? (systemctl status transmission-daemon)"


def preflight(daemon, destination):
    """Fail early if any part of a download-and-upload run can't work."""
    announced = []

    def announce():
        if not announced:
            log(f"    waiting up to {DAEMON_WAIT_SECONDS} s for Transmission to answer")
            announced.append(True)

    # it may just be starting
    if not daemon.wait_until_answering(DAEMON_WAIT_SECONDS, while_waiting=announce):
        raise UserError(NOT_ANSWERING)
    rclone.check_reachable(destination)


def _exit_code(items):
    return 1 if any(item.state == "failed" for item in items) else 0


# --- commands ------------------------------------------------------------------

def cmd_add(args, daemon):
    torrent = daemon.find(daemon.add(args.item))
    print(f"id {torrent.id}  {torrent.hash_string}  {torrent.name}")


def cmd_status(args, daemon):
    print(transmission.status_table(daemon.all()))


def cmd_info(args, daemon):
    print(transmission.info_text(daemon.find(transmission.parse_ref(args.torrent))))


def cmd_delete(args, daemon):
    torrents = [daemon.find(transmission.parse_ref(ref)) for ref in args.torrents]
    if not args.yes:
        for torrent in torrents:
            print(f"  {torrent.id}  {torrent.name}")
        try:
            answer = input("Delete these torrents AND their downloaded files? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "y":
            print("Cancelled.")
            return 1
    # by hash: numeric ids change when Transmission restarts
    for torrent in torrents:
        daemon.remove(torrent.hash_string)
        batches.PlanStore().forget(torrent.hash_string)
        print(f"Deleted: {torrent.name}")


def cmd_wait(args, daemon):
    torrent = daemon.find(transmission.parse_ref(args.torrent))
    settings = config.load()
    items = Pipeline(daemon, [Item(torrent_hash=torrent.hash_string)],
                     poll=settings.poll_seconds).run()
    for item in items:
        if item.state == "done":
            print(item.path)
    return _exit_code(items)


def cmd_fetch(args, daemon):
    transmission.parse_item(args.item)  # reject a typo before anything else
    return _transfer(args, daemon, lambda: [Item(source=args.item)])


def cmd_magnet_queue(args, daemon):
    path = Path(args.list)
    if not path.is_file():
        raise UserError(f"no such list file: {path}")
    with open(path, encoding="utf-8", errors="replace") as handle:
        return _transfer(args, daemon, lambda: list_items(handle),
                         parallel=args.jobs, summary=True)


def _transfer(args, daemon, make_items, parallel=1, summary=False):
    """Shared by fetch and magnet-queue: download, upload, verify, delete."""
    settings = config.load()
    destination = config.destination_for(settings, args.to, args.folder)
    switch = (VpnSwitch(settings.vpn, daemon, wait=DAEMON_WAIT_SECONDS)
              if args.switch_vpn else None)
    if switch is None:
        preflight(daemon, destination)
    else:
        switch.check_free()
        rclone.check_reachable(destination)  # Transmission may be off until we connect

    if args.background and not jobs.inside_job():
        # the same command again, run detached; the job does any VPN switching
        job, log_path = jobs.start(args.script, args.raw)
        print(f"Started job {job}")
        print(f"  follow it: tail -f {log_path}")
        print(f"  stop it:   torrent-manager jobs stop {job}")
        return 0

    with switch or contextlib.nullcontext():
        items = Pipeline(daemon, make_items(), destination=destination, delete=True,
                         parallel=parallel, poll=settings.poll_seconds,
                         switch=switch, batch_size=args.batch_size,
                         keep_free=settings.keep_free_mb * 1_000_000).run()
    if summary:
        failures = sum(item.state == "failed" for item in items)
        if failures:
            log(f"Finished with {failures} failure(s); anything not uploaded was left in place.")
        elif items:
            log("All torrents downloaded and uploaded.")
        else:
            log("The list has nothing to download.")
    return _exit_code(items)


def cmd_jobs(args, daemon):
    if args.action == "stop":
        jobs.stop(args.job)
        print(f"Stopped job {args.job}. Its torrents are still in Transmission.")
    else:
        print(jobs.describe())


# --- parsing -------------------------------------------------------------------

def _positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return value


def _add_to(parser):
    parser.add_argument("--to", metavar="DEST",
                        help="upload here instead of the destination in config.ini")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="torrent-manager", description="Manage Transmission torrents.",
        allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def command(name, function, help_text):
        sub = commands.add_parser(name, help=help_text, description=help_text,
                                  allow_abbrev=False)
        sub.set_defaults(function=function)
        return sub

    command("add", cmd_add, "add a torrent").add_argument(
        "item", help="magnet link, URL or .torrent file")
    command("status", cmd_status, "list all torrents")
    command("info", cmd_info, "details for one torrent").add_argument(
        "torrent", help="id or hash")
    delete = command("delete", cmd_delete, "delete torrents and their files")
    delete.add_argument("-y", "--yes", action="store_true", help="don't ask")
    delete.add_argument("torrents", nargs="+", metavar="torrent", help="id or hash")
    command("wait", cmd_wait, "wait until a torrent has downloaded").add_argument(
        "torrent", help="id or hash")

    fetch = command("fetch", cmd_fetch, "download, upload, then delete")
    queue = command("magnet-queue", cmd_magnet_queue, "fetch every entry in a list file")
    queue.add_argument("-j", "--jobs", type=_positive, default=1, metavar="N",
                       help="download N at once (default 1)")
    fetch.add_argument("item", help="magnet link, URL or .torrent file")
    queue.add_argument("list", help="file with one magnet link, URL or .torrent per line")
    for sub in (fetch, queue):
        sub.add_argument("-b", "--background", action="store_true",
                         help="keep running after you disconnect")
        sub.add_argument("--switch-vpn", action="store_true",
                         help="VPN on to download, off to upload")
        sub.add_argument("--batch-size", type=_positive, default=1, metavar="N",
                         help="if a torrent doesn't fit on the disk, take N of "
                              "its files at a time (default 1)")
        _add_to(sub)
        sub.add_argument("folder", nargs="?", help="subfolder at the destination")

    job_parser = command("jobs", cmd_jobs, "list or stop background jobs")
    actions = job_parser.add_subparsers(dest="action", metavar="[stop]")
    actions.add_parser("stop", help="stop a job").add_argument("job")
    return parser


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def _run(function):
    """Turn the expected failures into messages and exit codes."""
    signal.signal(signal.SIGTERM, _interrupt)  # what 'jobs stop' sends
    try:
        return function() or 0
    except KeyboardInterrupt:
        print("\nInterrupted. Torrents are left in Transmission.", file=sys.stderr)
        return 130
    except UserError as error:
        print(f"!! {error}", file=sys.stderr)
    except TransmissionConnectError:
        print(f"!! {NOT_ANSWERING}", file=sys.stderr)
    except TransmissionError as error:
        print(f"!! Transmission refused: {error}", file=sys.stderr)
    return 1


def torrent_manager(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    args = build_parser().parse_args(argv)
    args.raw, args.script = list(argv), str(Path(sys.argv[0]).resolve())
    return _run(lambda: args.function(args, Transmission()))


def remote_copy(argv=None):
    parser = argparse.ArgumentParser(
        prog="remote-copy", allow_abbrev=False,
        description="Upload a file or folder with rclone and verify it.")
    _add_to(parser)
    parser.add_argument("path", help="file or folder to upload")
    parser.add_argument("folder", nargs="?", help="subfolder at the destination")
    args = parser.parse_args(argv)

    def copy():
        if not Path(args.path).exists():
            raise UserError(f"no such file or folder: {args.path}")
        destination = config.destination_for(config.load(), args.to, args.folder)
        for start, options in ((rclone.start_copy, {"stats": rclone.LIVE_STATS}),
                               (rclone.start_verify, {})):
            process = start(args.path, destination, **options)
            try:
                code = process.wait()
            finally:
                if process.poll() is None:
                    process.terminate()
            if code != 0:
                raise UserError("upload failed")
        print(f"Uploaded and verified: {rclone.target_for(args.path, destination)}")

    return _run(copy)
