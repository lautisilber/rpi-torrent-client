#!/usr/bin/env bash
#
# install.sh - set up torrent-manager and remote-copy in this folder.
#
# Run as your normal user: ./install.sh
# Safe to run again. Run it again after moving this folder, after a Python
# upgrade, or after copying a newer version over it.

set -euo pipefail

die() { echo "!! $*" >&2; exit 1; }

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$DIR/.venv"
# The system's Python, so that switching versions with pyenv can't break this.
PYTHON=/usr/bin/python3

[ "$EUID" -ne 0 ] || die "run as your normal user, not with sudo"
[[ "$DIR" =~ ^[A-Za-z0-9_./-]+$ ]] || die "the folder's path can't contain spaces or symbols: $DIR"
"$PYTHON" -c 'import venv, ensurepip' 2>/dev/null || die "first: sudo apt-get install python3-venv"
command -v rclone >/dev/null || echo "Warning: rclone isn't installed; uploads need it."

echo "==> Virtual environment"
# pip stops working inside the environment if the system's Python has changed.
if ! "$VENV/bin/python" -m pip --version >/dev/null 2>&1; then
    rm -rf "$VENV"
    "$PYTHON" -m venv "$VENV"
fi
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -r "$DIR/requirements.txt"

# Make lib/ importable inside the environment.
site=$("$VENV/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
echo "$DIR/lib" > "$site/torrenttools.pth"

echo "==> Commands"
for command in "$DIR"/bin/torrent-manager "$DIR"/bin/remote-copy; do
    sed -i "1s|^#!.*|#!$VENV/bin/python|" "$command"
    chmod +x "$command"
    "$command" --help >/dev/null
done

if [ ! -f "$DIR/config.ini" ]; then
    cp "$DIR/config.example.ini" "$DIR/config.ini"
    echo "Created $DIR/config.ini (set the upload destination there)"
fi
mkdir -p "$DIR/logs" "$DIR/run"

echo "==> Shell"
sed "s|@INSTALL_DIR@|$DIR|g" "$DIR/shell.sh" > "$HOME/.torrent_tools.sh"
line='[ -f ~/.torrent_tools.sh ] && . ~/.torrent_tools.sh'
grep -qxF "$line" "$HOME/.bashrc" 2>/dev/null || printf '\n%s\n' "$line" >> "$HOME/.bashrc"

echo
echo "Installed. Open a new shell (or run: exec bash), then try: torrent-manager --help"
