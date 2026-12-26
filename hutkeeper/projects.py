"""State of the project folders in ~/Projects and of the machine itself.

Everything is read from the standard tools (git, systemctl, tmux, du), the
same way one would check it by hand over ssh. A failing command yields an
empty answer, never an exception: one broken project must not break the page.
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import config

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
SIZE_TTL = 300  # du over a .venv takes a moment; sizes change slowly


def root() -> Path:
    return Path(os.environ.get("HUTKEEPER_ROOT", Path.home() / "Projects"))


def run(cmd: list[str], cwd: Path | None = None, timeout: float = 10) -> str:
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout if r.returncode == 0 else ""


def act(cmd: list[str], cwd: Path | None = None, timeout: float = 120) -> tuple[bool, str]:
    """For actions: success and what the command said (stderr included)."""
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return r.returncode == 0, (r.stdout + r.stderr).strip()


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and name not in (".", "..")


def project_names() -> list[str]:
    try:
        return sorted((p.name for p in root().iterdir()
                       if p.is_dir() and valid_name(p.name)), key=str.lower)
    except OSError:
        return []


# --- git ----------------------------------------------------------------------

@dataclass
class Git:
    repo: bool = False
    asked: bool = True      # False: a folder not trusted yet, git was not run there
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    changes: int = 0
    remote: str = ""
    last_hash: str = ""
    last_date: datetime | None = None
    last_subject: str = ""


def parse_porcelain(text: str) -> Git:
    """`git status --porcelain=v2 --branch` -> branch, upstream, ahead/behind, changes."""
    g = Git(repo=True)
    for line in text.splitlines():
        if line.startswith("# branch.head "):
            g.branch = line.split(" ", 2)[2]
        elif line.startswith("# branch.upstream "):
            g.upstream = line.split(" ", 2)[2]
        elif line.startswith("# branch.ab "):
            m = re.match(r"# branch\.ab \+(\d+) -(\d+)", line)
            if m:
                g.ahead, g.behind = int(m[1]), int(m[2])
        elif line and not line.startswith("#"):
            g.changes += 1
    return g


def git_state(path: Path, trusted: set[str] | None = None) -> Git:
    """Only of a trusted folder: git runs commands that its .git/config names."""
    if not (path / ".git").exists():
        return Git()
    if str(path) not in (trusted_dirs() if trusted is None else trusted):
        return Git(repo=True, asked=False)
    g = parse_porcelain(run(["git", "status", "--porcelain=v2", "--branch"], cwd=path))
    g.remote = run(["git", "remote", "get-url", "origin"], cwd=path).strip()
    last = run(["git", "log", "-1", "--format=%h%x09%cI%x09%s"], cwd=path).strip()
    if last:
        h, date, subject = (last.split("\t", 2) + ["", ""])[:3]
        g.last_hash, g.last_subject = h, subject
        try:
            g.last_date = datetime.fromisoformat(date)
        except ValueError:
            pass
    return g


# --- Remote Control -----------------------------------------------------------

@dataclass
class Remote:
    enabled: bool = False
    active: bool = False
    state: str = ""          # Ready, Connected, ... as Claude shows it; "" = unknown
    used: int = 0            # running sessions
    capacity: int = 0
    sessions: list[str] = field(default_factory=list)
    started: float = 0       # unix time the service last started; 0 = not running
    trusted: bool = False    # trust question answered - without it it cannot start
    resumed: list[str] = field(default_factory=list)  # names of resumed sessions
    ids: list[str] = field(default_factory=list)       # ids of all running sessions
    unconnected: list[str] = field(default_factory=list)  # names of sessions the app cannot reach
    looping: bool = False    # ends right after every start, systemd keeps restarting it


LOOP_AFTER = 3  # restarts of hutkeeper-rc@ before it counts as a restart loop
_PANE_END = ("Continue coding", "Code anywhere", "Or ask Claude", "space to show")


def parse_pane(text: str) -> tuple[str, int, int, list[str]]:
    """What `claude remote-control` shows in its terminal:

        ·✔︎· Connected · MyApp · main
            Capacity: 1/32 · New sessions will be created in ...
            Fix the login page                <- one line per running session
        Continue coding in the Claude mobile app or ...
    """
    state, used, cap, sessions = "", 0, 0, []
    m = re.search(r"·\s*(Ready|Connected|Connecting|Reconnecting|Disconnected|Error)\b", text)
    if m:
        state = m[1]
    elif "Error" in text:
        state = "Error"
    else:
        # after a long reconnect Claude can lose its status block for good (5 December
        # 2026); then its last log line tells: "[21:05:04] Reconnected after 10m 23s"
        log = re.findall(r"^\[\d\d:\d\d:\d\d\] (.*)$", text, re.M)
        if log and log[-1].startswith("Reconnected after"):
            state = "Connected"
    lines = [ln.strip() for ln in text.splitlines()]
    for i, ln in enumerate(lines):
        c = re.match(r"Capacity:\s*(\d+)/(\d+)", ln)
        if c:
            used, cap = int(c[1]), int(c[2])
            for s in lines[i + 1:]:
                if not s or s.startswith(_PANE_END):
                    break
                sessions.append(s)
            break
    return state, used, cap, sessions


# --- running Claude sessions ---------------------------------------------------
#
# Every running Claude writes ~/.claude/sessions/<pid>.json: its session id
# (the transcript, for claude --resume), folder, tmux pane, name and status.
# The Remote Control server runs its sessions in tmux session rc-<project>,
# a resumed one (hutkeeper-resume@.service) runs in rs-<project>.

BRIDGE_WITHIN = 120  # seconds a session gets to connect to the app after its start
SESSION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")


@dataclass
class Session:
    id: str
    name: str
    status: str              # idle, busy, ... as Claude records it
    resumed: bool            # in a hutkeeper-resume@ unit, not in the Remote Control server
    unconnected: bool = False  # running, but the app cannot reach it
    pane: str = ""           # a resumed session's terminal, as tmux shows it
    app: str = ""            # its id in the app (session_...), once connected


def _unconnected(d: dict) -> bool:
    """No bridge to the app, past the time a healthy start needs. Claude writes the id once
    it is connected; started without a login it never does and does not try again
    (4 November 2026). A connection lost later: _dropped()."""
    started = d.get("startedAt")
    return (not d.get("bridgeSessionId") and isinstance(started, (int, float))
            and time.time() - started / 1000 > BRIDGE_WITHIN)


def _dropped(pane: str) -> bool:
    """A resumed session lost the app after it had it - its terminal says so, and the id in
    its file stays (4 December 2026: "OAuth token unavailable"). Only the last word counts:
    a session resumed again shows its old history, the old disconnect included, and then
    "/remote-control is active". Archived or deleted in the app is ended_in_app(), not this."""
    gone = pane.rfind("Remote Control disconnected")
    return gone > pane.rfind("remote-control is active") and not ended_in_app(pane)


def ended_in_app(pane: str) -> str:
    """A resumed session archived ("archived") or deleted ("deleted") in the app - its
    terminal says so, and it never connects again but would run on for good. Claude's
    words (2.1.337, code 4090): "...ended or archived from another device or app" or
    "...no longer reports this session - it may have been deleted..."; a session deleted
    while the machine was offline ends with "transport closed permanently (code 404)". The
    message may wrap in the terminal, so the lines after the last disconnect count."""
    gone = pane.rfind("Remote Control disconnected")
    if gone < 0 or gone < pane.rfind("remote-control is active"):
        return ""
    said = " ".join(pane[gone:gone + 600].split())
    if "code 404" in said or "may have been deleted" in said:
        return "deleted"
    return "archived" if "code 4090" in said else ""


def _needs_new(pane: str) -> bool:
    """The app takes the session's old one there no more, resuming it only loses it again:
    "Trusted devices now required - run /remote-control to start a new session" (23
    December 2026, the account had switched on trusted devices)."""
    if not _dropped(pane):
        return False
    said = " ".join(pane[pane.rfind("Remote Control disconnected"):][:600].split())
    return "run /remote-control to start a new session" in said


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _running() -> list[dict]:
    """What every Claude still alive on this machine wrote about itself."""
    out = []
    for f in sorted((Path.home() / ".claude/sessions").glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and _alive(d.get("pid")):
            out.append(d)
    return out


def live_ids() -> set[str]:
    """Ids of all sessions running on this machine, also in a terminal over ssh."""
    return {str(d.get("sessionId", "")) for d in _running()}


def sessions(name: str) -> list[Session]:
    """Claude sessions running in ~/Projects/<name> under Remote Control.
    Others there (a terminal over ssh) are none of Hutkeeper's business."""
    path, out, titles = str(root() / name), [], None
    shown = name.replace(".", "_")  # tmux allows no "." in a session's name, and as a target (-t)
    # it means a pane: so nothing here names one - each session has a server (-L) of its own
    for d in _running():
        if d.get("cwd") != path:
            continue
        sid, pane = str(d.get("sessionId", "")), str(d.get("tmux", ""))
        if not SESSION_ID_RE.match(sid) or not pane.startswith((f"rc-{shown}:", f"rs-{shown}:")):
            continue
        resumed = pane.startswith("rs-")
        screen = run(["tmux", "-L", f"rs-{sid}", "capture-pane", "-p"]) if resumed else ""
        if titles is None:
            titles = session_titles(name)  # as the app names it (sync_sessions asks)
        out.append(Session(sid, titles.get(sid) or str(d.get("name", "")), str(d.get("status", "")), resumed,
                           _unconnected(d) or _dropped(screen), screen,
                           app_id(str(d.get("bridgeSessionId") or ""))))
    known = {s.id for s in out}
    return out + [s for s in _stuck(name) if s.id not in known]


def _stuck(name: str) -> list[Session]:
    """Resumed sessions that stand at a question before Claude has really started (the ones
    of its very first start, 26 December 2026): it runs, but writes no file about itself
    yet. Only past the time a healthy start needs."""
    units = run(["systemctl", "--user", "list-units", "--plain", "--no-legend", "--state=active",
                 f"hutkeeper-resume@{name}:*"])
    ids = [m[1] for m in re.finditer(rf"^hutkeeper-resume@{re.escape(name)}:([0-9a-f-]+)\.service\s", units, re.M)]
    live, titles = live_ids() if ids else set(), session_titles(name) if ids else {}
    return [Session(i, titles.get(i, ""), "", True, True) for i in ids if i not in live
            and time.time() - started_at(resume_unit(name, i)) > BRIDGE_WITHIN]


def resume_unit(name: str, sid: str) -> str:
    return f"hutkeeper-resume@{name}:{sid}"


def stop_resumed(name: str) -> None:
    act(["systemctl", "--user", "stop", f"hutkeeper-resume@{name}:*"])


def _claude_projects() -> dict:
    try:
        data = json.loads((Path.home() / ".claude.json").read_text())
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in data.get("projects", {}).items() if isinstance(v, dict)}


def trusted_dirs() -> set[str]:
    """Folders whose trust question was answered (Claude keeps it in ~/.claude.json)."""
    return {k for k, v in _claude_projects().items() if v.get("hasTrustDialogAccepted")}


def set_up_dirs() -> set[str]:
    """Trusted folders whose spawn mode was chosen too: without it the Remote Control
    server systemd starts waits for that question forever (seen 19 December 2026)."""
    return {k for k, v in _claude_projects().items()
            if v.get("hasTrustDialogAccepted") and v.get("remoteControlSpawnMode")}


def started_at(unit: str) -> float:
    out = run(["systemctl", "--user", "show", "-p", "ActiveEnterTimestamp",
               "--timestamp=unix", unit]).strip()
    m = re.search(r"@(\d+)", out)
    return float(m[1]) if m else 0


def restart_loop(unit: str) -> bool:
    """The unit is waiting for yet another restart. systemd alone does not call this a
    failure: the tmux that starts Claude exits with 0. NRestarts only ever grows, so
    after an old restart or two a single new one counts for its RestartSec (30 s)."""
    return _in_loop(run(["systemctl", "--user", "show", "-p", "SubState", "-p", "NRestarts", unit]))


def _in_loop(show: str) -> bool:
    fields = dict(line.split("=", 1) for line in show.splitlines() if "=" in line)
    return fields.get("SubState") == "auto-restart" and int(fields.get("NRestarts") or 0) >= LOOP_AFTER


def looping_units() -> list[str]:
    """Instances of hutkeeper-rc@ in a restart loop - of all units systemd knows, so also
    one whose folder is gone, which the project list does not show."""
    out = run(["systemctl", "--user", "show", "hutkeeper-rc@*",
               "-p", "Id", "-p", "SubState", "-p", "NRestarts"])
    ids = (re.search(r"^Id=hutkeeper-rc@(.+)\.service$", b, re.M) for b in out.split("\n\n") if _in_loop(b))
    return sorted(m[1] for m in ids if m)


def unconnected_sessions() -> list[str]:
    """"<project>: <session>" for every session the app cannot reach."""
    return [f"{name}: {s.name or s.id[:8]}" for name in project_names()
            for s in sessions(name) if s.unconnected]


DOWN = ("Disconnected", "Error")  # a Remote Control server the app cannot reach


def disconnected_servers() -> list[tuple[str, str]]:
    """(project, state) for every Remote Control that runs but has lost the app."""
    out = []
    for name in project_names():
        if run(["systemctl", "--user", "is-active", f"hutkeeper-rc@{name}.service"]).strip() == "active":
            state = parse_pane(run(["tmux", "-L", f"rc-{name}", "capture-pane", "-p"]))[0]
            if state in DOWN:
                out.append((name, state))
    return out


def problems() -> dict[str, str]:
    """What the watch reports as it stands, by a key that stays the same while the problem
    lasts. Newer checks go here, so the watch needs no change for them."""
    out = {f"rc-down:{name}": f"Remote Control of {name} has lost the app ({state.lower()})"
           for name, state in disconnected_servers()}
    from . import cloud
    if cloud.deaf():
        out["app-silent"] = "Claude says nothing about the sessions in the app any more"
    days = expires_in_days()
    if days is not None and days <= EXPIRY_WARN_DAYS:
        out["login-expiry"] = (f"Claude's login expires in {max(days, 0):.0f} day(s) - "
                               "sign in again under Hutkeeper → Admin")
    return out


def write_health() -> None:
    """For a monitoring of your own: what needs attention, as JSON, rewritten every
    minute. Its age also tells whether Hutkeeper itself is still running."""
    f = config.status_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"logged_out": logged_out(), "looping": looping_units(),
                               "unconnected": unconnected_sessions(),
                               "problems": problems()}) + "\n")
    tmp.replace(f)


# --- Claude's login on this machine ----------------------------------------------------

AUTH_TTL = 20.0       # seconds; every page and every round asks, Claude starts slowly on a Pi
EXPIRY_WARN_DAYS = 3  # warn this long before the login runs out (4 December 2026 it just ended)
_auth: tuple[float, dict] = (0.0, {})


def auth_status() -> dict:
    """What `claude auth status` says ({} when nothing clear), cached for AUTH_TTL."""
    global _auth
    if time.monotonic() - _auth[0] < AUTH_TTL:
        return _auth[1]
    _, out = act(["claude", "auth", "status"], timeout=10)
    try:
        d = json.loads(out)
    except ValueError:
        d = {}
    _auth = (time.monotonic(), d if isinstance(d, dict) else {})
    return _auth[1]


def forget_auth() -> None:
    global _auth
    _auth = (0.0, {})


def logged_out() -> bool:
    """Claude on this machine has lost its login: a running Remote Control keeps going, but none
    can start any more. A check that fails or says nothing clear is no alarm."""
    return auth_status().get("loggedIn") is False


def first_start_done() -> bool:
    """Claude's questions at its very first start in a terminal (colours, security notes) are
    answered. `claude auth login` does not ask them and Remote Control runs without, but a
    resumed session is a Claude in a terminal: it would wait there, never to reach the app."""
    data = _json(Path.home() / ".claude.json")
    return data is None or data.get("hasCompletedOnboarding") is True  # None: unreadable, no alarm


def first_start_open() -> bool:
    """Signed in, but those questions are still open. No clear answer is no alarm."""
    return not first_start_done() and auth_status().get("loggedIn") is True


FIRST_START = ("Claude has not been started in a terminal on this machine yet and still has its first "
               "questions - a session could not go on. Answer them once under Admin, then try again.")


def login_expires() -> datetime | None:
    s = auth_status()
    try:
        return datetime.fromisoformat(str(s["loginExpiresAt"]).replace("Z", "+00:00")) \
            if s.get("loggedIn") else None
    except (KeyError, ValueError):
        return None


def expires_in_days() -> float | None:
    when = login_expires()
    return None if when is None else (when - datetime.now(timezone.utc)).total_seconds() / 86400


def new_in_app(name: str, s: Session) -> tuple[bool, str]:
    """/remote-control in a resumed session's terminal, as Claude asks for: it goes on in a
    new session of the app. Only at an empty prompt - else it would end up in what
    stands there."""
    sock = f"rs-{s.id}"
    prompt = [ln[1:].strip() for ln in s.pane.splitlines() if ln.startswith("\u276f")]
    if s.status == "busy" or not prompt or prompt[-1]:
        return False, "busy or something typed in its terminal - try again later"
    ok, out = act(["tmux", "-L", sock, "send-keys", "-l", "/remote-control"])
    if ok:
        time.sleep(1)  # the menu of commands opens first
        ok, out = act(["tmux", "-L", sock, "send-keys", "Enter"])
    if not ok:
        return False, out
    for _ in range(20):
        time.sleep(1)
        screen = run(["tmux", "-L", sock, "capture-pane", "-p"])
        if screen.rfind("remote-control is active") > screen.rfind("Remote Control disconnected"):
            return True, ""
    return False, "Claude did not connect it to a new session in the app"


def reconnect() -> tuple[bool, str]:
    """Everything that lost the app starts again, the clean way (systemd): a Remote Control
    server that is down, loops or has a session the app cannot reach restarts - its sessions
    come back with their history -, a resumed session the app cannot reach is resumed anew,
    or goes on in a new session of the app if it takes the old one no more (_needs_new).
    Without a login that would only start them without the app again (4 November 2026)."""
    forget_auth()
    if logged_out():
        return False, "Claude is not signed in on this machine - sign in first, then reconnect."
    if first_start_open():
        return False, FIRST_START
    trusted, done, failed = trusted_dirs(), [], []
    for name in project_names():
        r = remote_state(name, trusted)
        if not (r.enabled and r.trusted):
            continue
        running = sessions(name)
        if (r.looping or not r.active or r.state in DOWN
                or any(s.unconnected and not s.resumed for s in running)):
            ok, out = remote_action(name, "restart")
            (done if ok else failed).append(f"{name}" + ("" if ok else f" ({out})"))
        for s in running:
            if s.resumed and s.unconnected:
                ok, out = (new_in_app(name, s) if _needs_new(s.pane) else
                           act(["systemctl", "--user", "restart", resume_unit(name, s.id)]))
                label = f"{name}: {s.name or s.id[:8]}"
                (done if ok else failed).append(label + ("" if ok else f" ({out})"))
    if not done and not failed:
        return True, "Everything is connected - nothing to reconnect."
    msg = f"Reconnected: {', '.join(done)}." if done else ""
    return not failed, (msg + (f" Failed: {', '.join(failed)}." if failed else "")).strip()


def remote_state(name: str, trusted: set[str] | None = None) -> Remote:
    unit = f"hutkeeper-rc@{name}.service"
    r = Remote(
        enabled=run(["systemctl", "--user", "is-enabled", unit]).strip() == "enabled",
        active=run(["systemctl", "--user", "is-active", unit]).strip() == "active",
        trusted=str(root() / name) in (trusted if trusted is not None else trusted_dirs()),
    )
    if r.active:
        pane = run(["tmux", "-L", f"rc-{name}", "capture-pane", "-p"])
        r.state, r.used, r.capacity, r.sessions = parse_pane(pane)
        r.started = started_at(unit)
    elif r.enabled:
        r.looping = restart_loop(unit)
    # archived or deleted in the app: sync_sessions() notes it and ends it here too
    running = [s for s in sessions(name) if not (s.resumed and ended_in_app(s.pane))]
    r.ids = [s.id for s in running]
    r.resumed = [s.name or s.id[:8] for s in running if s.resumed]
    r.unconnected = [s.name or s.id[:8] for s in running if s.unconnected]
    if r.active and not r.capacity:
        # Claude's terminal can lose its status block for good (seen after a
        # reconnect) while the server keeps working: count its sessions here.
        r.sessions = [s.name or s.id[:8] for s in running if not s.resumed]
        r.used = len(r.sessions)
    return r


RC_ACTIONS = {
    "on": ["enable", "--now"],
    "off": ["disable", "--now"],
    "restart": ["restart"],
}


def remote_action(name: str, action: str) -> tuple[bool, str]:
    """Switch Remote Control for a project - always through systemd, whose
    ExecStop ends Claude with Ctrl-C so it signs off (never kill it hard).

    A restart ends the sessions the server runs (Claude archives them in the
    app as it signs off). So each comes back afterwards with its history, in the
    same session of the app (hutkeeper-resume@, resume()). Off ends the resumed ones
    too, and all of them go to the archive: they stay off."""
    if not valid_name(name) or not (root() / name).is_dir():
        return False, "No such project."
    if action not in RC_ACTIONS:
        return False, "Unknown action."
    if action != "off" and str(root() / name) not in trusted_dirs():
        return False, (f"{name} has not been trusted yet - Claude asks once per folder "
                       "before Remote Control can start.")
    if action == "restart":
        with _ledger_lock:
            return _restart(name)
    if action == "off":
        with _ledger_lock:
            _archive_all(name)
    ok, out = act(["systemctl", "--user", *RC_ACTIONS[action], f"hutkeeper-rc@{name}.service"])
    if action == "off":
        stop_resumed(name)
    return ok, out


# A project deleted past Hutkeeper (rm, a script) leaves its unit switched on: it
# starts every 30 seconds for good, and no page shows it - they list folders.
_orphans: set[str] = set()  # without a folder in the last round


def rc_units() -> set[str]:
    """Projects whose Remote Control is switched on or running, folder or not."""
    links = (Path.home() / ".config/systemd/user/default.target.wants").glob("hutkeeper-rc@*.service")
    out = run(["systemctl", "--user", "list-units", "--plain", "--no-legend",
               "--state=active,activating", "hutkeeper-rc@*"])
    units = [p.name for p in links] + [line.split()[0] for line in out.splitlines() if line.strip()]
    names = {u.removeprefix("hutkeeper-rc@").removesuffix(".service") for u in units}
    return {n for n in names if valid_name(n)}


def drop_orphans() -> list[str]:
    """Switch off Remote Control of projects whose folder is gone; what it did, for
    the log. Only once it was gone in two rounds: it may just be on the move."""
    global _orphans
    if not root().is_dir():
        return []
    gone = {n for n in rc_units() if not (root() / n).exists()}
    due, _orphans = gone & _orphans, gone
    log = []
    for name in sorted(due):
        unit, sock = f"hutkeeper-rc@{name}.service", f"rc-{name}"
        ok, out = act(["systemctl", "--user", "disable", unit])
        # Without the folder the unit's own ExecStop cannot run and systemd would end
        # Claude hard - so Ctrl-C from here first, then it signs off
        if run(["tmux", "-L", sock, "list-sessions"]):
            act(["tmux", "-L", sock, "send-keys", "C-c"])
            for _ in range(30):
                if not run(["tmux", "-L", sock, "list-sessions"]):
                    break
                time.sleep(1)
        stopped, why = act(["systemctl", "--user", "stop", unit])
        stop_resumed(name)
        log.append(f"{name}: folder is gone - Remote Control switched off" if ok and stopped else
                   f"{name}: folder is gone, but Remote Control could not be switched off: "
                   f"{why if ok else out}")
    return log


def _restart(name: str) -> tuple[bool, str]:
    """Called with _ledger_lock held: a round of sync_sessions() in between would find
    the server's sessions ended and archived (by this machine) and resume them a second time."""
    back = [s for s in sessions(name) if not s.resumed]
    if back and first_start_open():
        return False, FIRST_START
    ok, out = act(["systemctl", "--user", "restart", f"hutkeeper-rc@{name}.service"])
    if not ok:
        return ok, out
    failed = [s.name or s.id for s in back if not resume(name, s.id, s.app)[0]]
    if failed:
        return False, "Restarted, but could not resume: " + ", ".join(failed)
    return True, f"{len(back)} session(s) resumed." if back else ""


# --- Active, Archive, Trash: what the app did with a session --------------------
#
# A session archived in the app is archived here too: it never comes back by
# itself, only by hand from the archive (Sessions page, activate()). One deleted
# in the app goes to the project's trash (transcripts.delete). After a restart,
# an outage or a reboot exactly the active ones come back (resume), in their same
# session of the app.
#
# The ledger (ledger_file()) holds per project and session its id in the app and
# whether it is active; everything kept that is not active counts as archived -
# also older sessions Hutkeeper never saw running. Every round, sync_sessions():
# - a session running under Remote Control is active; its app id is noted from
#   ~/.claude/sessions/<pid>.json, the only place a session the server started
#   names it, and only while it runs;
# - a resumed one whose terminal says it was archived or deleted in the app is
#   ended here too (Ctrl-C) and archived or trashed;
# - an active one no longer running is asked about (cloud.look): deleted ->
#   trash; archived by you -> archive; still active, or archived only because
#   the machine itself ended it -> resumed.
# Its title in the app comes along (cloud.look), so Hutkeeper names a session as
# the app does: the machine itself only keeps a title set by hand (/rename).
#
# "Only because the machine itself ended it": Claude archives its session in the app
# whenever it signs off cleanly - a restart, Stop, a reboot - with the very event
# the app sends for yours (tested 2026-12-05). So every stop of hutkeeper-rc@ and
# hutkeeper-resume@ is noted (stopped_file(), written by hutkeeper-stopped from
# ExecStopPost), and an active session that ended with such a stop was archived
# by the machine. While the machine is down after a clean reboot its sessions are archived in
# the app already: archiving one there changes nothing (deleting does) - it comes
# back, archive it again.
#
# Until 2026-12-05 sessions lost with an outage went on a list to decide by hand:
# they came back as twins in the app, and the machine could not tell the ones archived
# there. Both are solved now - see resume() and cloud.py.

KEEP_EVERY = 60            # seconds between two rounds
_UNSETTLED = ("Connecting", "Reconnecting", "Disconnected", "Error")  # server without the app
STOP_WINDOW = 3 * KEEP_EVERY  # a stop counts for active sessions last seen running this long before it
RETRY_AFTER = 300          # seconds before a resume that did not take is tried again
TRIES = 3                  # then the session goes to the archive (and the log says so)
CHECK_ARCHIVE_EVERY = 600  # how often archived ones are asked whether deleted in the app
TITLE_EVERY = 300          # how often a running one is asked its title (every round while it has none)
_ledger_lock = threading.Lock()
_archive_checked = 0.0


def ledger_file() -> Path:
    return Path.home() / ".local/state/hutkeeper/ledger.json"


def stopped_file() -> Path:
    """One line per stop of hutkeeper-rc@<project> or hutkeeper-resume@<project>:<id>:
    "<instance> <unix time>" (hutkeeper-stopped)."""
    return Path.home() / ".local/state/hutkeeper/stopped"


def app_id(s: str) -> str:
    """session_<x> for Claude's session_<x> or cse_<x>; "" for anything else."""
    m = re.match(r"^(?:cse|session)_([A-Za-z0-9]{8,64})$", s)
    return f"session_{m[1]}" if m else ""


def _write(f: Path, data: object) -> None:
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n")
    tmp.replace(f)


def _ledger() -> dict[str, dict[str, dict]]:
    data = _json(ledger_file()) or {}
    return {n: {s: e for s, e in v.items() if SESSION_ID_RE.match(s) and isinstance(e, dict)}
            for n, v in data.items() if valid_name(n) and isinstance(v, dict)}


def _stops() -> list[tuple[str, float]]:
    """The stops noted since the last round - taken off the file."""
    f = stopped_file()
    tmp = f.with_name(f.name + ".reading")
    try:
        f.replace(tmp)
        text = tmp.read_text()
    except OSError:
        return []
    finally:
        tmp.unlink(missing_ok=True)
    out = []
    for line in text.splitlines():
        inst, _, t = line.strip().rpartition(" ")
        try:
            out.append((inst, float(t)))
        except ValueError:
            pass
    return out


def _transcript(name: str, sid: str) -> Path:
    return transcript_dir(root() / name) / f"{sid}.jsonl"


def _owner(f: Path) -> tuple[str, str]:
    """Account and organization the session belongs to, from its transcript, else
    Claude's sign-in."""
    acct = org = ""
    try:
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"session-owner"' in line:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    acct, org = str(d.get("accountUuid") or acct), str(d.get("organizationUuid") or org)
    except OSError:
        pass
    if not (acct and org):
        oa = (_json(Path.home() / ".claude.json") or {}).get("oauthAccount") or {}
        acct, org = str(oa.get("accountUuid") or ""), str(oa.get("organizationUuid") or "")
    return acct, org


def point(name: str, sid: str, app: str) -> bool:
    """Name the session's id in the app in its transcript, the way Claude does for a
    session it resumed. `claude --resume --remote-control` then joins that same session
    in the app - and takes it out of the archive there - instead of making a new one; a
    session the server started has no such line and would come back as a twin. Only for
    a session that is not running (tested 2026-12-05, Claude Code 2.1.337)."""
    f, app = _transcript(name, sid), app_id(app)
    if not app or f.is_symlink() or not f.is_file():
        return False
    cse, last = "cse_" + app.split("_", 1)[1], ""
    try:
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"bridge-session"' in line:
                    try:
                        last = str(json.loads(line).get("bridgeSessionId") or last)
                    except ValueError:
                        pass
    except OSError:
        return False
    if last == cse:
        return True
    acct, org = _owner(f)
    if not (acct and org):
        return False
    line = json.dumps({"type": "bridge-session", "sessionId": sid, "bridgeSessionId": cse,
                       "lastSequenceNum": 0, "ownerAccountUuid": acct,
                       "ownerOrganizationUuid": org}, separators=(",", ":"))
    try:
        with f.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        return False
    return True


def resume(name: str, sid: str, app: str = "") -> tuple[bool, str]:
    """Start the session again with Remote Control (hutkeeper-resume@), in its session
    of the app if its id there is known."""
    point(name, sid, app)
    return act(["systemctl", "--user", "start", resume_unit(name, sid)])


def _archive_all(name: str) -> None:
    """Remote Control switched off (with _ledger_lock held): its sessions end and stay
    off - in the archive, as the app shows them too."""
    led = _ledger()
    book = led.setdefault(name, {})
    for s in sessions(name):
        e = book.setdefault(s.id, {})
        if s.app:
            e["app"] = s.app
    for e in book.values():
        e["state"] = "archived"
    _write(ledger_file(), led)


def _trash(name: str, sid: str) -> bool:
    from . import transcripts  # it imports this module
    return transcripts.delete(name, [sid])[0]


def sync_sessions() -> list[str]:
    """One round (see above); what it did, for the log."""
    global _archive_checked
    from . import cloud
    with _ledger_lock:
        led, now, log = _ledger(), time.time(), []
        before = json.dumps(led, sort_keys=True)
        names = project_names()
        led = {n: led.get(n, {}) for n in names}  # a project gone: its sessions with it
        running: dict[str, set[str]] = {}
        for name in names:
            book, running[name] = led[name], set()
            pane = run(["tmux", "-L", f"rc-{name}", "capture-pane", "-p"])
            server_online = parse_pane(pane)[0] not in _UNSETTLED
            for s in sessions(name):
                e = book.setdefault(s.id, {"state": "active"})
                ended = ended_in_app(s.pane) if s.resumed else ""
                if ended:
                    if e.get("state") == "active":
                        e["state"] = ended
                        log.append(f"{name}: session {s.id[:8]} {ended} in the app - ended here too")
                    act(["systemctl", "--user", "stop", "--no-block", resume_unit(name, s.id)])
                    continue
                running[name].add(s.id)
                for k in ("machine_ended", "tried", "tries"):
                    e.pop(k, None)
                # online: a stop now would archive it in the app - offline it cannot
                e.update(state="active", seen=now, resumed=s.resumed,
                         online=not s.unconnected and (s.resumed or server_online))
                if s.app:
                    e["app"] = s.app
        for inst, t in _stops():  # the machine ended these itself, and so archived them in the app
            name, _, sid = inst.partition(":")
            for i, e in led.get(name, {}).items():
                if (e.get("state") == "active" and i not in running[name] and e.get("online")
                        and (i == sid if sid else not e.get("resumed"))
                        and t - STOP_WINDOW <= e.get("seen", 0) <= t + 5):
                    e["machine_ended"] = t
        for name, book in led.items():  # what Claude no longer keeps: nothing to do
            for i in [i for i in book if i not in running[name] and not _transcript(name, i).is_file()]:
                del book[i]
        waiting = [(n, i, e) for n, book in led.items() for i, e in book.items()
                   if e.get("state") == "active" and i not in running[n]]
        deleted = [(n, i) for n, book in led.items() for i, e in book.items()
                   if e.get("state") == "deleted" and i not in running[n]]
        archived = [(n, i, e) for n, book in led.items() for i, e in book.items()
                    if e.get("state") == "archived" and e.get("app")
                    ] if now - _archive_checked >= CHECK_ARCHIVE_EVERY else []
        titling = [e for n in running for i in running[n] if (e := led[n][i]).get("app")
                   and now - e.get("titled", 0) >= (TITLE_EVERY if e.get("title") else KEEP_EVERY)]
        ask = [e["app"] for e in titling + [e for _, _, e in waiting + archived] if e.get("app")]
        looked = cloud.look(ask) if ask and not logged_out() else {}
        said = {i: st for i, (st, _) in looked.items() if st}
        for e in titling + [e for _, _, e in waiting + archived]:
            if e.get("app") in looked:
                e["titled"] = now
                if looked[e["app"]][1]:
                    e["title"] = looked[e["app"]][1]
        if archived and said:
            _archive_checked = now
        for n, i, e in archived:
            st = said.get(e["app"], "")
            if st == "gone":
                deleted.append((n, i))
            elif st == "active":  # taken out of the archive in the app
                e.update(state="active", machine_ended=now)
                log.append(f"{n}: session {i[:8]} active again in the app - it comes back")
                waiting.append((n, i, e))
        for n, i, e in waiting:
            st = said.get(e["app"], "") if e.get("app") else "active"
            if st == "gone":
                deleted.append((n, i))
            elif st == "archived" and not e.get("machine_ended"):
                e["state"] = "archived"
                log.append(f"{n}: session {i[:8]} archived in the app - in the archive")
            elif st and now - e.get("tried", 0) >= RETRY_AFTER \
                    and not logged_out() and not first_start_open() \
                    and run(["systemctl", "--user", "is-enabled", f"hutkeeper-rc@{n}.service"]).strip() == "enabled":
                if e.get("tries", 0) >= TRIES:
                    e["state"] = "archived"
                    log.append(f"{n}: session {i[:8]} did not come back after {TRIES} tries - in the archive")
                    continue
                ok, out = resume(n, i, e.get("app", ""))
                e.update(tried=now, tries=e.get("tries", 0) + 1)
                log.append(f"{n}: session {i[:8]} resumed" + ("" if ok else f" - failed: {out}"))
        for n, i in dict.fromkeys(deleted):
            if _trash(n, i):
                led[n].pop(i, None)
                log.append(f"{n}: session {i[:8]} deleted in the app - in the trash")
        led = {n: book for n, book in led.items() if book}
        if json.dumps(led, sort_keys=True) != before:
            _write(ledger_file(), led)
        return log


def session_states(name: str) -> dict[str, str]:
    """Session id -> "active" for the project's active sessions (the rest is archived)."""
    return {i: str(e.get("state", "")) for i, e in _ledger().get(name, {}).items()}


def session_titles(name: str) -> dict[str, str]:
    """Session id -> its title in the app, where Hutkeeper learnt it."""
    return {i: e["title"] for i, e in _ledger().get(name, {}).items()
            if isinstance(e, dict) and isinstance(e.get("title"), str) and e["title"]}


def activate(name: str, sid: str) -> tuple[bool, str]:
    """From the archive (by hand): resumed with Remote Control, in its session of the
    app, which takes it out of the archive there too."""
    if not valid_name(name) or not (root() / name).is_dir():
        return False, "No such project."
    if not SESSION_ID_RE.match(sid) or not _transcript(name, sid).is_file():
        return False, "No such session."
    if sid in live_ids():
        return False, "It is running already."
    if logged_out():
        return False, "Claude is not signed in on this machine - sign in first (Admin)."
    if first_start_open():
        return False, FIRST_START
    with _ledger_lock:
        led = _ledger()
        e = led.setdefault(name, {}).setdefault(sid, {})
        ok, out = resume(name, sid, e.get("app", ""))
        if ok:
            e.pop("machine_ended", None)
            e.update(state="active", tried=time.time(), tries=1)
            _write(ledger_file(), led)
    return (True, f"Session {sid[:8]} is active again - also in the app.") if ok else (False, out or "Failed.")


# --- the permission mode new sessions start in ---------------------------------
#
# Claude takes permissions.defaultMode from ~/.claude/settings.json (user),
# <project>/.claude/settings.json (the repo's) and .claude/settings.local.json
# (this machine's, git-ignored) - the later one wins. "auto" counts only from
# the user's file: a repo must not grant it to itself. So a project in auto has
# no mode of its own and follows the machine's default; any other mode goes into its
# settings.local.json. A running session keeps its mode (switched in the app);
# a resumed one is a new process and starts in the project's.

MODES = {"auto": "Auto", "acceptEdits": "Accept edits", "default": "Ask", "plan": "Plan"}


@dataclass
class Mode:
    mode: str
    source: str  # "machine" (~/.claude/settings.json), "project" (settings.local.json), "repo"


MAX_JSON = 32 << 20  # ~/.claude.json grows to some MB


def _json(path: Path) -> dict | None:
    """The file's object, {} if there is none, None if it cannot be read. A
    repo may bring it: no device, nothing huge, nothing nested without end."""
    try:
        if not path.exists():
            return {}
        if not path.is_file() or path.stat().st_size > MAX_JSON:
            return None
        data = json.loads(path.read_text())
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _mode_in(path: Path) -> str:
    perms = (_json(path) or {}).get("permissions")
    m = perms.get("defaultMode") if isinstance(perms, dict) else None
    return ("default" if m == "manual" else m) if isinstance(m, str) else ""


def machine_mode() -> str:
    return _mode_in(Path.home() / ".claude/settings.json") or "default"


def project_mode(name: str) -> Mode:
    d = root() / name / ".claude"
    for source, f in (("project", "settings.local.json"), ("repo", "settings.json")):
        m = _mode_in(d / f)
        if m and m not in ("auto", "bypassPermissions"):  # Claude ignores both from a project
            return Mode(m, source)
    return Mode(machine_mode(), "machine")


def set_mode(name: str, mode: str) -> tuple[bool, str]:
    if not valid_name(name) or not (root() / name).is_dir():
        return False, "No such project."
    if mode not in MODES:
        return False, "Unknown mode."
    d = root() / name / ".claude"
    f = d / "settings.local.json"
    if d.is_symlink() or f.is_symlink():  # a repo could lead it to the user's own files
        return False, f"{name}: .claude/settings.local.json is a link - left alone."
    data = _json(f)
    perms = {} if data is None else data.get("permissions", {})
    if data is None or not isinstance(perms, dict):
        return False, f"{name}: .claude/settings.local.json is not valid - left alone."
    if mode == "auto":
        perms.pop("defaultMode", None)
    else:
        perms["defaultMode"] = mode
    if perms:
        data["permissions"] = perms
    else:
        data.pop("permissions", None)
    try:
        if data:
            d.mkdir(exist_ok=True)
            # a session may read it any moment: never half written, and under
            # a name the repo cannot know, or it could be a link as well
            fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=d)
            with os.fdopen(fd, "w") as out:
                out.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            os.replace(tmp, f)
        elif f.exists():
            f.unlink()  # it held nothing but the mode
    except OSError as e:
        return False, f"{name}: {e}"
    now = project_mode(name)
    if now.mode != mode:
        why = ("the repo's .claude/settings.json sets it" if now.source == "repo" else
               "Claude takes auto only as the machine's default, from ~/.claude/settings.json")
        return False, f"New sessions of {name} start in {MODES.get(now.mode, now.mode)}: {why}."
    return True, f"New sessions of {name} start in {MODES[mode]}."


# --- sessions on disk, sizes --------------------------------------------------

def transcript_dir(path: Path) -> Path:
    """Where Claude keeps the sessions of a folder: ~/.claude/projects/<path
    with every non-alnum as '-'>/."""
    return Path.home() / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(path))


def history(path: Path) -> tuple[int, datetime | None]:
    """Claude sessions in this folder, running or not: their count and the newest one."""
    d = transcript_dir(path)
    try:
        files = [f for f in d.glob("*.jsonl") if f.stat().st_size > 0]
    except OSError:
        return 0, None
    if not files:
        return 0, None
    newest = max(f.stat().st_mtime for f in files)
    return len(files), datetime.fromtimestamp(newest, timezone.utc)


_sizes: dict[Path, tuple[float, int]] = {}


def size(path: Path) -> int:
    """Bytes below path (du -sb), cached for SIZE_TTL seconds; 0 if missing."""
    hit = _sizes.get(path)
    if hit and time.monotonic() - hit[0] < SIZE_TTL:
        return hit[1]
    out = run(["du", "-sb", str(path)], timeout=60).split("\t", 1)[0]
    n = int(out) if out.isdigit() else 0
    _sizes[path] = (time.monotonic(), n)
    return n


# --- one project, all projects ------------------------------------------------

@dataclass
class Project:
    name: str
    git: Git
    remote: Remote
    size: int
    venv_size: int
    history: int
    last_session: datetime | None
    mode: Mode


def project(name: str, trusted: set[str] | None = None) -> Project:
    path = root() / name
    venv = path / ".venv"
    count, last = history(path)
    return Project(name=name, git=git_state(path, trusted), remote=remote_state(name, trusted),
                   size=size(path), venv_size=size(venv) if venv.is_dir() else 0,
                   history=count, last_session=last, mode=project_mode(name))


def all_projects() -> list[Project]:
    names, trusted = project_names(), trusted_dirs()
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda n: project(n, trusted), names))


# --- the machine itself --------------------------------------------------------------

@dataclass
class System:
    mem_total: int
    mem_available: int
    disk_total: int
    disk_free: int
    load: float


def system() -> System:
    mem = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0]) * 1024
    except (OSError, ValueError):
        pass
    disk = shutil.disk_usage(Path.home())
    return System(mem_total=mem.get("MemTotal", 0), mem_available=mem.get("MemAvailable", 0),
                  disk_total=disk.total, disk_free=disk.free, load=os.getloadavg()[0])
