#!/bin/bash
# Installs or updates Hutkeeper for the current user, no sudo:
#   ./install.sh [--claude-md]
# Installs a copy (~/.local/lib/hutkeeper), so work in this folder never
# changes what runs - only the next install does.
#   --claude-md  also tell Claude about the shared folder (~/.claude/CLAUDE.md,
#                see claude-user.md); a file someone else wrote is left alone
set -euo pipefail
cd "$(dirname "$0")"

lib=~/.local/lib/hutkeeper units=~/.config/systemd/user conf=~/.config/hutkeeper/config.env
[ -e "$conf" ] || install -D -m 600 config.env.example "$conf"
get() { sed -n "s/^$1=//p" "$conf" | tail -1; }
if [ -z "$(get HUTKEEPER_OWNER)" ]; then
    echo "First set HUTKEEPER_OWNER in $conf, then run this again." >&2
    exit 1
fi

[ -x "$lib/venv/bin/python" ] || python3 -m venv "$lib/venv"
"$lib/venv/bin/pip" install -q --upgrade .
install -m 755 bin/hutkeeper-resume bin/hutkeeper-stopped "$lib/"
mkdir -p "$units" ~/Projects ~/Files
install -m 644 systemd/*.service "$units/"

if [ "${1:-}" = --claude-md ]; then
    mem=~/.claude/CLAUDE.md
    if [ ! -e "$mem" ] || head -1 "$mem" | grep -q '^<!-- Hutkeeper'; then
        mkdir -p ~/.claude
        url=$(get HUTKEEPER_URL)
        sed "s|@URL@|${url:-https://<address of Hutkeeper>}|" claude-user.md > "$mem"
    else
        echo "$mem was not written by Hutkeeper - left alone; see claude-user.md"
    fi
fi

systemctl --user daemon-reload
systemctl --user enable hutkeeper.service
systemctl --user restart hutkeeper.service
systemctl --user try-restart hutkeeper-outside.service  # if on: the new code

# Without this the services end when you log out
[ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = yes ] ||
    echo "Once, so it keeps running when you are logged out: sudo loginctl enable-linger $USER"

sleep 2
systemctl --user --no-pager status hutkeeper.service | head -3
echo "Hutkeeper listens on 127.0.0.1:8790. HTTPS in front of it, once:"
echo "  tailscale serve --bg --https=443 http://127.0.0.1:8790"
