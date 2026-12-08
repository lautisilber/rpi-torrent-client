# Raspberry Pi torrent box behind a VPN

Runs Transmission on a Raspberry Pi so that it can only torrent through a
WireGuard VPN, with commands to download, upload the result with
[rclone](https://rclone.org/) (iCloud Drive by default) and delete the local copy.

Written for Raspberry Pi OS based on Debian 13 "trixie", and used on a
Raspberry Pi Zero.

## Contents

| Path | What it is |
|---|---|
| `setup-pi-torrent.sh` | Sets up a fresh Pi: packages, WireGuard, Transmission, VPN protections, aliases and the commands |
| `torrent-tools/` | The `torrent-manager` and `remote-copy` commands (Python) |
| `torrent-tools/install.sh` | Installs or updates those commands on the Pi |
| `torrent-tools/uninstall.sh` | Removes only those commands |
| `uninstall-pi-torrent.sh` | Undoes the whole setup, including the VPN protections |

## Setting up a new Pi

You need `sudo` access and a WireGuard config from your VPN whose `AllowedIPs`
includes `0.0.0.0/0`, with no `Table` or `FwMark` lines.

1. Copy the files to the Pi:
   ```bash
   scp -r setup-pi-torrent.sh torrent-tools your-wireguard.conf user@pi:
   ```
2. On the Pi, as your normal user (not root):
   ```bash
   ./setup-pi-torrent.sh your-wireguard.conf
   ```
3. Open a new shell, then set up uploads (see [iCloud](#icloud)).
4. Delete the copy of the WireGuard config from your home folder. It contains
   your private key.

The script can be run again safely. It leaves the VPN off.

> The setup script has not yet been run from start to finish on a fresh image.
> If installing the Python library fails at the end, reboot and run it again.

## Everyday use

### VPN and service

These aliases are installed by the setup script, as `~/.vpn_aliases.sh`.
`torrent-tools` doesn't include them.

| Command | Does |
|---|---|
| `vpn-on` | Connect the VPN. Transmission starts with it |
| `vpn-off` | Disconnect the VPN. Transmission stops with it |
| `vpn-whats-my-ip` | Show your public IP address |
| `torrent-on`, `torrent-off` | Start or stop Transmission by hand (starting needs the VPN) |

The VPN is off after a reboot until you run `vpn-on`.

### `torrent-manager`

Unless you pass [`--switch-vpn`](#switching-the-vpn-off-for-uploads), the
commands only talk to Transmission: **they don't check for a VPN**. Keeping
torrent traffic inside the VPN is done entirely at the system level (see
[How torrenting is kept inside the VPN](#how-torrenting-is-kept-inside-the-vpn)).
Without those protections, torrents use your normal connection. The commands
expect Transmission's RPC on `localhost:9091` without a password, which the
setup script configures.

| Command | Does |
|---|---|
| `torrent-manager add <item>` | Add a torrent |
| `torrent-manager status` | List all torrents |
| `torrent-manager info <id\|hash>` | Show details of one torrent |
| `torrent-manager delete [-y] <id\|hash>...` | Delete torrents **and their files**. `-y` skips the question |
| `torrent-manager wait <id\|hash>` | Wait for a download, then print its path |
| `torrent-manager fetch [-b] [--switch-vpn] [--batch-size N] [--to DEST] <item> [folder]` | Download, upload, verify, delete |
| `torrent-manager magnet-queue [-j N] [-b] [--switch-vpn] [--batch-size N] [--to DEST] <list> [folder]` | `fetch` every entry in a list file |
| `torrent-manager jobs` | List background jobs |
| `torrent-manager jobs stop <job>` | Stop a background job |

An `<item>` is a magnet link, an `http(s)` URL or a `.torrent` file. Put magnet
links in quotes, because they contain `&`.

```bash
vpn-on
torrent-manager fetch 'magnet:?xt=urn:btih:...' Movies
torrent-manager magnet-queue -j 2 -b list.txt Movies
```

### How `fetch` and `magnet-queue` behave

- Before starting, they check that Transmission answers (waiting up to 90 s) and
  that the upload destination is reachable.
- A torrent and its files are deleted from the Pi **only after** the upload
  succeeds and a check of file names and sizes passes. This applies even if you
  had added the torrent yourself earlier.
- If an upload fails, everything stays on the Pi. Run the same command again.
- If Transmission stops during a download, they wait and carry on once it is
  back. With the VPN guard installed, that is what happens on `vpn-off` and
  `vpn-on`.
- `Ctrl-C` stops the command. Torrents stay in Transmission.
- There is no time limit: a torrent with no peers waits indefinitely.

### Torrents bigger than the free space

If a torrent with several files (a series, say) doesn't fit on the disk,
`fetch` and `magnet-queue` take it a few files at a time: download, upload,
verify, delete from the Pi, then the next ones. `--batch-size N` sets how many
files go together (default 1). A torrent that fits is downloaded whole, and
`--batch-size` then has no effect.

```bash
torrent-manager fetch -b --batch-size 3 'magnet:?xt=urn:btih:...' Series
```

- Files are taken in name order, so episode 2 comes before episode 10. Every
  file counts, including subtitles and other small ones.
- If `N` files don't fit together, fewer are taken. If a single file doesn't
  fit, the torrent is paused with an error. A torrent of one file can't be split.
- Running the same command again skips files already at the destination with
  the same size.
- Files you unticked in the web interface beforehand are left out.
- Between batches the torrent is removed and added again, so it doesn't seed,
  and a magnet link has to find its file list each time.
- With `--switch-vpn`, the VPN is switched once per batch.
- With `-j` above 1, torrents compete for space, and one can be paused for lack
  of room that another would have freed. Run the command again afterwards.
- `keep_free_mb` in `config.ini` sets how much space is left unused (default
  500).

### Switching the VPN off for uploads

With `--switch-vpn`, `fetch` and `magnet-queue` have the VPN on while torrents
download and off while results upload:

```bash
torrent-manager magnet-queue --switch-vpn -b list.txt Movies
```

For each upload they stop Transmission, turn the VPN off, upload and verify,
turn the VPN on, start Transmission and delete what was uploaded.

- Transmission is stopped before the VPN goes down; if it still answers, the VPN
  stays up and the run fails. It is only started once the VPN is up.
- Downloads and uploads take turns. As soon as one torrent finishes, **all of
  Transmission pauses** until the upload is done, including other downloads
  (`-j`) and torrents you added yourself.
- If the VPN can't be brought back after an upload, the run keeps trying.
- When the run ends, fails or is stopped, the VPN and Transmission are put back
  as they were when it started. Nothing is put back after a power cut; with the
  setup script's configuration the VPN is then off.
- Uploads use your normal connection and public IP address.
- Only one run can switch the VPN at a time. Don't use `vpn-on`, `vpn-off` or
  `torrent-on` while it does. Without the VPN guard, starting Transmission
  during an upload would torrent outside the VPN.
- Use `-b`: if changing the network drops your SSH session, a foreground run
  dies with it.
- `sudo` must not ask for a password. The commands that are run can be changed
  in the `[vpn]` section of `config.ini`.

### List files

One item per line. Blank lines and lines starting with `#` are skipped.

```text
# films
magnet:?xt=urn:btih:...
https://example.org/something.torrent
files/another.torrent
```

Relative file paths are resolved from the folder you run the command in. Lines
appended while the queue is running are picked up.

`-j N` downloads `N` torrents at once (default 1). Uploads always run one at a
time. Transmission itself allows 5 active downloads unless you change its
settings.

### Background jobs

`-b` keeps a `fetch` or `magnet-queue` running after you disconnect from SSH,
and prints a job id and a log file to follow:

```bash
torrent-manager magnet-queue -b list.txt
tail -f ~/torrent-tools/logs/<job>.log
torrent-manager jobs
torrent-manager jobs stop <job>
```

Jobs don't survive a reboot; run the same command again to resume. Logs
accumulate in `~/torrent-tools/logs/`.

### `remote-copy`

Uploads a file or folder and verifies it, without deleting anything:

```bash
remote-copy [--to DEST] <path> [folder]
```

## Configuration

Settings are in `~/torrent-tools/config.ini`, created from
`config.example.ini` on the first install and never overwritten:

```ini
[upload]
destination = icloud-drive:
poll_seconds = 15
keep_free_mb = 500
```

`destination` is any rclone destination: a remote (`icloud-drive:`), a folder
in a remote (`gdrive:Media/Torrents`) or an absolute local path
(`/mnt/usb/torrents`). A remote needs its colon. `--to` overrides it for one
run, and `[folder]` adds a subfolder. Comments must be on their own line.

## iCloud

Run `rclone config` and create a remote named `icloud-drive` of type
`iclouddrive`.

- Use your normal Apple ID password and a 2FA code. App-specific passwords are
  not accepted.
- On your iPhone, **Access iCloud Data on the Web** must be on.
- The login expires periodically (rclone's documentation says after 30 days).
  To renew it, run `rclone config`, choose `e` (edit) and enter the password
  again. `rclone config reconnect` did not work with this backend in rclone
  1.76.0.
- Error `-20101` means Apple rejected the sign-in. Check the password at
  icloud.com before retrying, as repeated attempts may lock the account. If it
  works there, try creating a new remote.

## How torrenting is kept inside the VPN

1. **Service dependency:** Transmission refuses to start unless the `wg0`
   interface exists.
2. **Guard service:** `transmission-vpn-guard` starts and stops Transmission as
   `wg0` appears and disappears.
3. **Firewall kill switch:** `iptables` and `ip6tables` reject traffic from the
   `debian-transmission` user unless it goes through `wg0` or loopback. The
   exceptions are WireGuard's own encrypted packets, and web UI replies to the
   local network.

The firewall script is installed as `~/transmission/transmission_firewall.sh`.
After editing it, apply and save it:

```bash
sudo ~/transmission/transmission_firewall.sh
sudo netfilter-persistent save
```

Limits worth knowing:

- Only Transmission is restricted. Everything else, including uploads, uses
  whatever connection the Pi currently has.
- The first two protections react to the interface, not the health of the
  tunnel. If the VPN server stops responding, Transmission keeps running but
  transfers nothing.
- If `wg0` is removed other than by `vpn-off`, routing and DNS settings can be
  left behind. A reboot clears them.

## Web interface

Transmission listens only on the Pi itself, without a password, so any user
logged in to the Pi can control it. To use the web interface from another
computer, open an SSH tunnel and visit <http://localhost:9091>:

```bash
ssh -L 9091:localhost:9091 user@pi
```

## Troubleshooting

| Symptom | What to check |
|---|---|
| `Transmission isn't answering` | `systemctl status transmission-daemon`. With the VPN guard installed, run `vpn-on` |
| `not enough disk space` | `torrent-manager status` for what is using it; delete what you don't need and run the command again |
| `can't reach <remote>:` | Renew the rclone login (see [iCloud](#icloud)) |
| Downloads stay at 0 kB/s | `vpn-whats-my-ip` should respond with the VPN's address |
| `another job is already handling this torrent` | `torrent-manager jobs` |
| Commands not found | Open a new shell (`exec bash`) |

## Updating an installed Pi

From the repository folder on your computer:

```bash
rsync -a --exclude .venv --exclude config.ini torrent-tools/ user@pi:torrent-tools/
ssh user@pi '~/torrent-tools/install.sh'
```

## Uninstalling

### Only the commands

The counterpart of `install.sh`:

```bash
~/torrent-tools/uninstall.sh [--purge]
```

It removes the virtual environment and takes `torrent-manager` and
`remote-copy` off your `PATH`. `config.ini` and logs are kept unless you pass
`--purge`. It refuses to run while a background job is running.

Transmission, its torrents, the VPN, its protections and aliases, and the
rclone login are not touched. The folder stays, so `install.sh` puts everything back.

### The whole setup

Copy `uninstall-pi-torrent.sh` to the Pi and run it as your normal user:

```bash
./uninstall-pi-torrent.sh [-y] [--remove-vpn-config]
```

It stops background jobs, stops and **masks** Transmission, and only then
removes the VPN guard service, the VPN requirement, the firewall kill switch,
`~/torrent-tools` (including `config.ini` and logs) and the VPN aliases. `-y`
skips the question. `--remove-vpn-config` also turns the VPN off and deletes
`/etc/wireguard/wg0.conf` and its backup.

Downloads, Transmission's settings, the rclone login, installed packages and
backup files are kept; the script prints where they are.

Transmission stays masked so that it can't torrent unprotected. Running the
setup script again restores everything. `sudo systemctl unmask
transmission-daemon` makes it usable **without** the VPN protections.

> `uninstall-pi-torrent.sh` has been tested only against stand-in system
> commands, not on a real Pi.

## Development

- `install.sh` creates `torrent-tools/.venv` from `/usr/bin/python3`, installs
  `requirements.txt` into it (nothing system-wide), points the shebangs in
  `bin/` at it, and installs `shell.sh`, which adds the commands to your `PATH`,
  as `~/.torrent_tools.sh`. Run it again after moving the folder or upgrading
  Python.
- Don't run `install.sh` inside a Git clone: rewriting the shebangs modifies
  tracked files. Copy `torrent-tools` elsewhere first.
- The only direct dependency is
  [`transmission-rpc`](https://github.com/Trim21/transmission-rpc).

| Module in `lib/torrenttools/` | Responsibility |
|---|---|
| `cli.py` | Argument parsing and one function per command |
| `config.py` | `config.ini` and destinations |
| `transmission.py` | Talking to Transmission and reading torrent state |
| `rclone.py` | Copying, verifying and reachability |
| `pipeline.py` | The single add, wait, upload and delete engine |
| `jobs.py` | Background jobs |
| `batches.py` | Choosing files when a torrent doesn't fit on the disk |
| `vpn.py` | Switching the VPN for `--switch-vpn` |

`wait`, `fetch` and `magnet-queue` all run through `pipeline.py`; change the
download behaviour there.
