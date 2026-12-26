#!/bin/bash
# The way of a stranger on a fresh machine, for CI: install, doctor, first
# account, a project with Remote Control, update, uninstall - with the real
# systemd and tmux. Only Claude is a stand-in. Not for a machine you use.
set -euo pipefail
[ "${CI:-}" = true ] || { echo "Only on a throwaway machine (CI=true)." >&2; exit 1; }
cd "$(dirname "$0")/.."
step() { echo; echo "=== $*"; }
fail() { echo "FAILED: $*" >&2; journalctl --user -n 40 --no-pager >&2 || true; exit 1; }
base=http://localhost:8790 jar=$(mktemp)
web() { curl -sS -b "$jar" -c "$jar" -H "Origin: $base" "$@"; }

step "A stand-in for Claude"
mkdir -p ~/.local/bin
cat > ~/.local/bin/claude <<'STANDIN'
#!/bin/bash
case "$*" in
--version) echo "2.1.0 (Claude Code)" ;;
--help) echo "  --remote-control [name]" ;;
"auth status"*) echo '{"loggedIn": true, "authMethod": "claude.ai", "email": "anna@example.com"}' ;;
remote-control*) trap 'echo signed off >> ~/claude-signed-off; exit 0' INT; echo "·✔︎· Ready · demo · main"; while :; do sleep 0.2; done ;;
*) exit 1 ;;
esac
STANDIN
chmod +x ~/.local/bin/claude

step "Install"
./install.sh --url "$base" --claude-md | tee install.log
grep -q '^ok  Hutkeeper answers at' install.log || fail "doctor does not reach it"
grep -q '^HUTKEEPER_URL=http://localhost:8790$' ~/.config/hutkeeper/config.env || fail "address not set"
grep -q "$base/files/" ~/.claude/CLAUDE.md || fail "CLAUDE.md"
~/.local/bin/hutkeeper doctor && fail "doctor misses that Claude was never started in a terminal"
echo '{"hasCompletedOnboarding": true}' > ~/.claude.json
~/.local/bin/hutkeeper doctor || fail "doctor finds something missing"

step "The first account"
code=$(sed -n 's/^Code  *\([A-Z0-9-]*\).*/\1/p' install.log)
link=$(web -o /dev/null -w '%{redirect_url}' -d "name=anna" -d "code=$code" "$base/setup")
[[ "$link" == "$base/welcome/"* ]] || fail "setup: $link"
web -o /dev/null -d "password=correct horse" -d "again=correct horse" "$link"
web "$base/" | grep -q 'New project' || fail "not signed in"
[ "$(curl -s -o /dev/null -w '%{http_code}' "$base/files")" = 303 ] || fail "open without signing in"

step "A project with Remote Control (a dot in its name: tmux reads it as a pane)"
web -o /dev/null -d "name=demo.app" -d "kind=empty" "$base/new"
[ -d ~/Projects/demo.app/.git ] || fail "no project"
echo "{\"hasCompletedOnboarding\": true, \"projects\": {\"$HOME/Projects/demo.app\": {\"hasTrustDialogAccepted\": true}}}" > ~/.claude.json
web -o /dev/null -d "action=on" "$base/project/demo.app/rc"
systemctl --user is-active hutkeeper-rc@demo.app || fail "Remote Control does not run"
sleep 1
web "$base/" | grep -q 'Ready' || fail "the page does not see it"
pid=$(tmux -L rc-demo.app display -p '#{pid}')
[ "$(readlink "/proc/$(tmux -L rc-demo.app display -p '#{pane_pid}')/cwd")" = "$HOME/Projects/demo.app" ] || fail "wrong folder"

step "Update: the session goes on, accounts and settings stay"
./install.sh > update.log
[ "$(tmux -L rc-demo.app display -p '#{pid}')" = "$pid" ] || fail "the update ended the session"
! grep -q '^Code' update.log || fail "a setup code although there is an account"
web "$base/account" | grep -q anna || fail "signed out by the update"

step "Uninstall"
./uninstall.sh --yes
[ -s ~/claude-signed-off ] || fail "Claude was killed instead of stopped"
! tmux -L rc-demo.app has-session 2>/dev/null || fail "tmux still runs"
[ -z "$(systemctl --user list-units --all --plain --no-legend 'hutkeeper*')" ] || fail "units left"
[ -z "$(find ~/.config/systemd/user ~/.local/bin ~/.local/lib -name '*hutkeeper*')" ] || fail "files left"
for kept in ~/Projects/demo.app/.git ~/.config/hutkeeper/accounts.db; do [ -e "$kept" ] || fail "$kept is gone"; done
step "All good"
