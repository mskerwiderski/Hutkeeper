#!/bin/bash
# Installs or updates Hutkeeper for the current user, no sudo:
#   ./install.sh [--url https://address] [--claude-md]
# Installs a copy (~/.local/lib/hutkeeper), so work in this folder never
# changes what runs - only the next install does. An update ends no session:
# only Hutkeeper itself restarts. Undo: ./uninstall.sh
#   --url        the address you will open it with (HUTKEEPER_URL in config.env)
#   --claude-md  also tell Claude about the shared folder (~/.claude/CLAUDE.md,
#                see claude-user.md); a file someone else wrote is left alone
set -euo pipefail
cd "$(dirname "$0")"

stop() { echo "$*" >&2; exit 1; }
lib=~/.local/lib/hutkeeper units=~/.config/systemd/user conf=~/.config/hutkeeper/config.env
url="" md=""
while [ $# -gt 0 ]; do
    case "$1" in
    --url) url=${2:-}
        [[ "$url" =~ ^https?://[A-Za-z0-9.:-]+$ ]] || stop "--url wants an address like https://hut.example.com"
        shift ;;
    --claude-md) md=1 ;;
    *) stop "Usage: ./install.sh [--url https://address] [--claude-md]" ;;
    esac
    shift
done

# --- before anything is changed: what it cannot do without ---
[ "$(id -u)" != 0 ] || stop "Not as root: install it as the user Claude Code works as."
python=""
for p in python3 python3.14 python3.13 python3.12; do
    if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then python=$p; break; fi
done
[ -n "$python" ] || stop "Python 3.12 or newer is needed (Debian 13, Ubuntu 24.04 and later have it)."
"$python" -c 'import ensurepip, venv' 2>/dev/null || stop "Python's venv is missing: sudo apt install python3-venv"
systemctl --user show-environment >/dev/null 2>&1 ||
    stop "systemd does not answer for this user. Log in directly (SSH or console), not through su or sudo."

# --- settings: put there once, then yours ---
[ -e "$conf" ] || install -D -m 600 config.env.example "$conf"
get() { sed -n "s/^$1=//p" "$conf" | tail -1; }
if [ -n "$url" ]; then
    if grep -q '^HUTKEEPER_URL=' "$conf"; then sed -i "s|^HUTKEEPER_URL=.*|HUTKEEPER_URL=$url|" "$conf"
    else printf '\nHUTKEEPER_URL=%s\n' "$url" >> "$conf"; fi
fi
root=$(get HUTKEEPER_ROOT) files=$(get HUTKEEPER_FILES) port=$(get HUTKEEPER_PORT)

# --- the program ---
# a venv whose Python is gone (system upgrade) is made anew
"$lib/venv/bin/python" -c 'import pip' 2>/dev/null || "$python" -m venv --clear "$lib/venv"
"$lib/venv/bin/pip" install -q --disable-pip-version-check --upgrade .
install -m 755 bin/hutkeeper-resume bin/hutkeeper-stopped "$lib/"
mkdir -p "$units" ~/.local/bin "${root:-$HOME/Projects}" "${files:-$HOME/Files}"
ln -sfn "$lib/venv/bin/hutkeeper" ~/.local/bin/hutkeeper
install -m 644 systemd/*.service "$units/"

if [ -n "$md" ]; then
    mem=~/.claude/CLAUDE.md
    if [ ! -e "$mem" ] || head -1 "$mem" | grep -q '^<!-- Hutkeeper'; then
        mkdir -p ~/.claude
        at=$(get HUTKEEPER_URL)
        sed "s|@URL@|${at:-https://<address of Hutkeeper>}|" claude-user.md > "$mem"
    else
        echo "$mem was not written by Hutkeeper - left alone; see claude-user.md"
    fi
fi

systemctl --user daemon-reload
systemctl --user enable -q hutkeeper.service
systemctl --user restart hutkeeper.service
systemctl --user try-restart hutkeeper-outside.service  # if on: the new code
for _ in $(seq 40); do  # until it listens, 10 s at most
    if (exec 3<>"/dev/tcp/127.0.0.1/${port:-8790}") 2>/dev/null; then break; fi
    sleep 0.25
done

echo "Hutkeeper $("$lib/venv/bin/hutkeeper" --version) is installed. What it finds here (hutkeeper doctor):"
echo
"$lib/venv/bin/hutkeeper" doctor || true
# Nobody has an account yet: the code for the first one
if code=$("$lib/venv/bin/hutkeeper" setup-code 2>/dev/null); then
    printf '\nThe first account:\n%s\n' "$code"
fi
