#!/usr/bin/env bash
#
# uninstall.sh - undo install.sh: remove torrent-manager and remote-copy.
#
# Usage (as your normal user):
#   ./uninstall.sh [--purge] [--aliases]
#
#   --purge    also delete config.ini and the logs
#   --aliases  also remove the vpn-* and torrent-on/off aliases
#
# Transmission, its torrents and downloads, the VPN and its protections and the
# rclone login are not touched. This folder is left in place; install.sh puts
# the commands back.

set -euo pipefail

die() { echo "!! $*" >&2; exit 1; }

usage="usage: $0 [--purge] [--aliases]"
purge=0
aliases=0
for argument in "$@"; do
    case $argument in
        --purge) purge=1 ;;
        --aliases) aliases=1 ;;
        -h|--help) echo "$usage"; exit 0 ;;
        *) die "$usage" ;;
    esac
done

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

[ "$EUID" -ne 0 ] || die "run as your normal user, not with sudo"

# Removing the environment under a running job would break it halfway.
if [ -x "$DIR/.venv/bin/python" ]; then
    listing=$("$DIR/bin/torrent-manager" jobs 2>/dev/null || true)
    if grep -qE '^[0-9][0-9-]*  running  ' <<<"$listing"; then
        echo "$listing" >&2
        die "a background job is running; stop it with: torrent-manager jobs stop <job>"
    fi
fi

echo "==> Shell"
toolkit="$HOME/.torrent_toolkit.sh"
if [ ! -f "$toolkit" ]; then
    echo "No $toolkit to change"
elif [ "$(head -n 1 "$toolkit")" != "$(head -n 1 "$DIR/shell.sh")" ] ||
     { grep -q 'export PATH=' "$toolkit" && ! grep -qF "$DIR/bin:" "$toolkit"; }; then
    echo "Left $toolkit alone: it wasn't installed from this folder"
elif [ "$aliases" = 1 ]; then
    rm -f "$toolkit"
    line='[ -f ~/.torrent_toolkit.sh ] && . ~/.torrent_toolkit.sh'
    if grep -qxF "$line" "$HOME/.bashrc" 2>/dev/null; then
        cp -p "$HOME/.bashrc" "$HOME/.bashrc.bak-$(date +%Y%m%d-%H%M%S)"
        rest=$(grep -vxF "$line" "$HOME/.bashrc" || true)
        printf '%s\n' "$rest" > "$HOME/.bashrc"
    fi
    echo "Removed the commands and aliases"
else
    # drop only the PATH block; the vpn-* and torrent-on/off aliases stay
    rest=$(sed '/^# torrent-manager and remote-copy$/,/^esac$/d' "$toolkit")
    printf '%s\n' "$rest" > "$toolkit"
    echo "Removed the commands from PATH (the aliases stay; --aliases removes them)"
fi

echo "==> Virtual environment and generated files"
rm -rf "$DIR/.venv" "$DIR/run"
find "$DIR/lib" -type d -name __pycache__ -prune -exec rm -rf {} +
# put back the shebangs that install.sh rewrote
for command in "$DIR"/bin/torrent-manager "$DIR"/bin/remote-copy; do
    sed -i '1s|^#!.*|#!/usr/bin/env python3|' "$command"
done

if [ "$purge" = 1 ]; then
    rm -rf "$DIR/config.ini" "$DIR/logs"
else
    echo "Kept config.ini and logs (--purge deletes them)"
fi

echo
echo "Uninstalled. Open a new shell (or run: exec bash)."
echo "To remove the files too, delete $DIR"
