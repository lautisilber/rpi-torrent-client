#!/usr/bin/env bash
#
# uninstall.sh - undo install.sh: remove torrent-manager and remote-copy.
#
# Usage (as your normal user):
#   ./uninstall.sh [--purge]
#
#   --purge    also delete config.ini and the logs
#
# Transmission, its torrents and downloads, the VPN and its protections and the
# rclone login are not touched. This folder is left in place; install.sh puts
# the commands back.

set -euo pipefail

die() { echo "!! $*" >&2; exit 1; }

usage="usage: $0 [--purge]"
purge=0
for argument in "$@"; do
    case $argument in
        --purge) purge=1 ;;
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
shell_file="$HOME/.torrent_tools.sh"
if [ -f "$shell_file" ] && ! grep -qF "$DIR/bin:" "$shell_file"; then
    echo "Left $shell_file alone: it belongs to an installation in another folder"
else
    rm -f "$shell_file"
    line='[ -f ~/.torrent_tools.sh ] && . ~/.torrent_tools.sh'
    if grep -qxF "$line" "$HOME/.bashrc" 2>/dev/null; then
        cp -p "$HOME/.bashrc" "$HOME/.bashrc.bak-$(date +%Y%m%d-%H%M%S)"
        rest=$(grep -vxF "$line" "$HOME/.bashrc" || true)
        printf '%s\n' "$rest" > "$HOME/.bashrc"
    fi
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
