#!/bin/bash
# Removes Hutkeeper from the current user, no sudo:
#   ./uninstall.sh [--yes]
# Your projects, files and Claude's sessions stay, and so do Hutkeeper's
# settings and accounts - it says where.
set -euo pipefail

lib="$HOME/.local/lib/hutkeeper" units="$HOME/.config/systemd/user"
if grep -qE 'hutkeeper-(rc|resume)@' /proc/self/cgroup; then
    echo "This terminal belongs to a Claude session that Hutkeeper runs - it would end half way." >&2
    echo "Run it from another one (SSH or console)." >&2
    exit 1
fi
if [ "${1:-}" != --yes ]; then
    echo "Stops Hutkeeper and every Remote Control and session it runs, and removes the program."
    read -r -p "Go on? [y/N] " answer
    [ "$answer" = y ] || [ "$answer" = Y ] || exit 1
fi

# Hutkeeper first, or it would bring back what stops. Then the sessions, each
# the clean way, so that Claude signs off in the app.
for unit in hutkeeper hutkeeper-outside hutkeeper-funnel; do
    systemctl --user disable --now -q "$unit.service" 2>/dev/null || true
done
{
    systemctl --user list-units --all --plain --no-legend 'hutkeeper-resume@*' 'hutkeeper-rc@*' | awk '{print $1}'
    find "$units" -name 'hutkeeper-rc@?*.service' -printf '%f\n' 2>/dev/null || true
} | sort -ru | while read -r unit; do
    echo "Stopping $unit"
    systemctl --user stop "$unit" || true
    systemctl --user disable -q "$unit" 2>/dev/null || true
done

for unit in hutkeeper hutkeeper-outside hutkeeper-funnel hutkeeper-rc@ hutkeeper-resume@; do
    rm -f "$units/$unit.service"
done
systemctl --user daemon-reload
systemctl --user reset-failed 'hutkeeper*' 2>/dev/null || true
if [ -L "$HOME/.local/bin/hutkeeper" ]; then rm -f "$HOME/.local/bin/hutkeeper"; fi
rm -rf "$lib"

echo "Hutkeeper is gone. Still there:"
echo "  your projects and files"
kept() { if [ -e "$1" ]; then echo "  $1 - $2"; fi; }
kept "$HOME/.config/hutkeeper" "settings and accounts"
kept "$HOME/.local/state/hutkeeper" "notes about sessions"
kept "$HOME/.local/share/hutkeeper-funnel" "the Tailscale node for Files from outside; remove it in Tailscale's admin console too"
if head -1 "$HOME/.claude/CLAUDE.md" 2>/dev/null | grep -q '^<!-- Hutkeeper'; then
    echo "  $HOME/.claude/CLAUDE.md - what Claude knows about sharing files here"
fi
