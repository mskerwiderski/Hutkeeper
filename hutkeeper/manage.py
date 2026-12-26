"""Create and delete project folders in ~/Projects.

Nothing is ever deleted outright: a deleted project moves to
~/Projects/.trash/<name>-<time>; only "Empty trash" removes for good.
A GitHub repository is never deleted.
"""

import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import projects

TRASH = ".trash"
# What "Clone a URL" takes: https without a password in it, or ssh. Nothing
# else - git also knows transports that run a command (ext::).
CLONE_URL_RE = re.compile(r"^(https://[A-Za-z0-9.-]+(:\d+)?/[^\s@]+"
                          r"|ssh://[A-Za-z0-9][^\s]*|[A-Za-z0-9][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*:[^\s-][^\s]*)\Z")
_github_user = ""


def trash_dir() -> Path:
    return projects.root() / TRASH


def check_new_name(name: str) -> str:
    """'' if name can become a new project, else why not."""
    if not projects.valid_name(name):
        return "Use letters, digits, '.', '_' or '-' (no spaces, not starting with '.' or '-')."
    if (projects.root() / name).exists():
        return f"{name} already exists."
    return ""


def github_user() -> str:
    """The account the GitHub CLI is signed in with, "" without one (then only
    a URL or an empty folder is offered). Asked again until there is one."""
    global _github_user
    if not _github_user:
        _github_user = projects.run(["gh", "api", "user", "--jq", ".login"], timeout=15).strip()
    return _github_user


def github_repos() -> list[str]:
    """Own GitHub repos that are not yet a folder here (for 'clone')."""
    if not github_user():
        return []
    out = projects.run(["gh", "repo", "list", github_user(), "--limit", "300",
                        "--json", "name", "--jq", ".[].name"], timeout=30)
    have = set(projects.project_names())
    return sorted((n for n in out.split() if n not in have), key=str.lower)


def create(name: str, kind: str, mode: str = "auto", url: str = "") -> tuple[bool, str]:
    """A new project whose sessions start in mode (projects.set_mode)."""
    why = check_new_name(name) or ("" if mode in projects.MODES else "Unknown mode.")
    if why:
        return False, why
    ok, msg = _create(name, kind, url.strip())
    if not ok:
        return ok, msg
    ok, out = projects.set_mode(name, mode)
    return True, msg if ok else f"{msg}\n{out}"  # the project is there either way


def _create(name: str, kind: str, url: str) -> tuple[bool, str]:
    path = projects.root() / name
    if kind == "empty":
        path.mkdir()
        ok, out = projects.act(["git", "init", "-q", "-b", "main"], cwd=path)
        return ok, f"{name} created (empty, git initialised)." if ok else out
    if kind == "url":
        if not CLONE_URL_RE.match(url):
            return False, "Use an https:// address without a password in it, or an ssh one (git@host:path)."
        ok, out = projects.act(["git", "clone", "-q", "--", url, str(path)], timeout=600)
        return ok, f"{name} cloned." if ok else out
    if kind in ("clone", "github"):
        repo = f"{github_user()}/{name}"
        if not github_user():
            return False, "The GitHub CLI is not signed in on this machine (gh auth login)."
        if kind == "github":
            ok, out = projects.act(["gh", "repo", "create", repo, "--private"], timeout=60)
            if not ok:
                return False, out
        # gh clones over https or ssh, whichever it is set to
        ok, out = projects.act(["gh", "repo", "clone", repo, str(path), "--", "-q"], timeout=600)
        done = "created as a private GitHub repo and cloned" if kind == "github" else "cloned from GitHub"
        return ok, f"{name} {done}." if ok else out
    return False, "Unknown kind."


# --- trust: a terminal in the page -------------------------------------------
#
# `claude remote-control` asks once per folder whether to trust it, only in a
# terminal, and refuses an answer that comes too fast ("arrived too quickly
# after the question to count") - a person is meant to answer it. So the page
# shows that terminal (a tmux session on this machine) and the owner presses the keys:
# every key goes out only on a click, from a fixed set. Hutkeeper never
# answers by itself. Finish ends it with Ctrl-C (so it signs off) and starts
# the systemd service (hutkeeper-rc@.service).

# Since December 2026 the trust question is a menu (preselected: "No, cancel"):
# Down, then Enter. y + Enter would confirm "No" and end the terminal.
SETUP_KEYS = {"up": "Up", "down": "Down", "y": "y", "n": "n", "1": "1", "2": "2",
              "enter": "Enter"}
SETUP_BARE = {"up", "down", "enter"}  # sent alone; the others with Enter
SETUP_MAX = 900  # seconds; an abandoned setup ends itself (SIGINT = Ctrl-C)


def _sock(name: str) -> str:
    return f"setup-{name}"  # not rc-…: that is a project's own


def _project_dir(name: str) -> Path | None:
    path = projects.root() / name
    return path if projects.valid_name(name) and path.is_dir() else None


def setup_running(name: str) -> bool:
    return bool(projects.run(["tmux", "-L", _sock(name), "list-sessions"]))


def setup_start(name: str) -> tuple[bool, str]:
    path = _project_dir(name)
    if path is None:
        return False, "No such project."
    if setup_running(name):
        return True, ""
    if projects.remote_state(name).active:
        return False, f"Remote Control for {name} is running already."
    cmd = (f"timeout --foreground -s INT {SETUP_MAX} claude remote-control --name {name} "
           "--no-create-session-in-dir")
    return projects.act(["tmux", "-L", _sock(name), "new-session", "-d", "-s", "setup",
                         "-x", "120", "-y", "40", "-c", str(path), cmd])


def setup_screen(name: str) -> str:
    if _project_dir(name) is None:
        return ""
    return projects.run(["tmux", "-L", _sock(name), "capture-pane", "-p", "-t", "setup"])


def setup_key(name: str, key: str) -> tuple[bool, str]:
    if _project_dir(name) is None or key not in SETUP_KEYS:
        return False, "Not allowed."
    if not setup_running(name):
        return False, "The terminal has ended."
    keys = [SETUP_KEYS[key]] if key in SETUP_BARE else [SETUP_KEYS[key], "Enter"]
    return projects.act(["tmux", "-L", _sock(name), "send-keys", "-t", "setup", *keys])


def _setup_end(name: str) -> None:
    """Ctrl-C and wait until Claude has signed off; never kill it while it runs."""
    projects.act(["tmux", "-L", _sock(name), "send-keys", "-t", "setup", "C-c"])
    for _ in range(40):
        if not setup_running(name):
            return
        time.sleep(0.5)
    projects.act(["tmux", "-L", _sock(name), "kill-server"])


def setup_finish(name: str) -> tuple[bool, str]:
    if _project_dir(name) is None:
        return False, "No such project."
    path = str(projects.root() / name)
    if path not in projects.trusted_dirs():
        return False, f"{name} is not trusted - answer the question first (↓, Enter)."
    if path not in projects.set_up_dirs():
        return False, "Choose the spawn mode first (1), then Finish."
    _setup_end(name)
    ok, out = projects.remote_action(name, "on")
    return ok, f"{name} trusted, Remote Control started." if ok else out


def setup_cancel(name: str) -> tuple[bool, str]:
    if _project_dir(name) is None:
        return False, "No such project."
    _setup_end(name)
    return True, "Cancelled."


# --- Claude's login: a terminal in the page as well --------------------------
#
# When Claude's login on this machine runs out (4 December 2026), `claude auth login`
# signs it in again. It shows a link to open in a browser; there one signs in
# and gets a code to paste back. The page shows that terminal and the owner
# pastes the code - Hutkeeper passes on exactly that, nothing it makes up.
# Where Claude never ran in a terminal, its first questions follow in the same
# terminal (projects.first_start_done), answered with the keys below it.

LOGIN_SOCK = "claude-login"
LOGIN_MAX = 900  # seconds; an abandoned sign-in ends itself (SIGINT = Ctrl-C)
LOGIN_END = "[sign-in ended]"
LOGIN_KEYS = {"up": "Up", "down": "Down", "enter": "Enter"}
LOGIN_CODE_RE = re.compile(r"^[A-Za-z0-9#._~-]{8,512}\Z")


_first = False  # the terminal also asks Claude's first questions


def login_running() -> bool:
    return bool(projects.run(["tmux", "-L", LOGIN_SOCK, "list-sessions"]))


def login_start() -> tuple[bool, str]:
    global _first
    if login_running():
        return True, ""
    projects.forget_auth()
    _first = not projects.first_start_done()
    limit = f"timeout --foreground -s INT {LOGIN_MAX}"
    steps = [f"{limit} claude auth login --claudeai"] if not projects.first_start_open() else []
    if _first:
        steps.append(f"{limit} claude")
    # a folder of its own: Claude's first questions come before the one whether to trust it,
    # and that one is never answered here
    where = projects.ledger_file().parent / "first-start"
    where.mkdir(parents=True, exist_ok=True)
    # the screen stays a minute after Claude ends, so the page can show how it went.
    # --foreground: else timeout puts Claude in a background process group, and the
    # kernel stops it at its first touch of the terminal - the page stays empty
    cmd = f"{' && '.join(steps)}; echo; echo '{LOGIN_END}'; sleep 60"
    return projects.act(["tmux", "-L", LOGIN_SOCK, "new-session", "-d", "-s", "login",
                         "-x", "200", "-y", "50", "-c", str(where), cmd])


def login_screen() -> str:
    """-J joins what tmux wrapped: the sign-in link is longer than a line."""
    return projects.run(["tmux", "-L", LOGIN_SOCK, "capture-pane", "-p", "-J", "-t", "login"])


def login_asks_first() -> bool:
    return _first


def login_done(screen: str) -> bool:
    """Signed in and nothing left to ask. After its first questions Claude would run on."""
    return (projects.auth_status().get("loggedIn") is True and projects.first_start_done()
            and (_first or LOGIN_END in screen))


def login_key(key: str) -> tuple[bool, str]:
    if key not in LOGIN_KEYS:
        return False, "Not allowed."
    if not login_running():
        return False, "The terminal has ended - start it again."
    return projects.act(["tmux", "-L", LOGIN_SOCK, "send-keys", "-t", "login", LOGIN_KEYS[key]])


def login_code(code: str) -> tuple[bool, str]:
    code = code.strip()
    if not LOGIN_CODE_RE.match(code):
        return False, "That does not look like the code the sign-in page shows."
    if not login_running():
        return False, "The sign-in has ended - start it again."
    ok, out = projects.act(["tmux", "-L", LOGIN_SOCK, "send-keys", "-t", "login", "-l", code])
    if ok:
        ok, out = projects.act(["tmux", "-L", LOGIN_SOCK, "send-keys", "-t", "login", "Enter"])
    projects.forget_auth()
    return ok, "" if ok else out


def login_cancel() -> tuple[bool, str]:
    """Ctrl-C for Claude, then for the minute the screen stays; never left behind."""
    projects.act(["tmux", "-L", LOGIN_SOCK, "send-keys", "-t", "login", "C-c"])
    for _ in range(20):
        if not login_running():
            break
        projects.act(["tmux", "-L", LOGIN_SOCK, "send-keys", "-t", "login", "C-c"])
        time.sleep(0.5)
    else:
        projects.act(["tmux", "-L", LOGIN_SOCK, "kill-server"])
    projects.forget_auth()
    return True, "Sign-in closed."


# --- delete, trash ------------------------------------------------------------

def unsaved_work(g: projects.Git) -> list[str]:
    """What would be lost if the folder were gone (GitHub only has what was pushed)."""
    if not g.asked:
        return ["not trusted yet - whether all of it is on GitHub was not checked"]
    if not g.repo:
        return ["not a git repository - nothing of it is on GitHub"]
    why = []
    if g.changes:
        why.append(f"{g.changes} uncommitted change(s)")
    if not g.upstream:
        why.append("branch has no upstream - not pushed")
    elif g.ahead:
        why.append(f"{g.ahead} commit(s) not pushed")
    return why


def delete(name: str, confirm: str, accept_loss: bool) -> tuple[bool, str]:
    path = projects.root() / name
    if not projects.valid_name(name) or not path.is_dir():
        return False, "No such project."
    if confirm != name:
        return False, "Type the project name to confirm."
    if unsaved_work(projects.git_state(path)) and not accept_loss:
        return False, f"{name} has unsaved work - tick the box to delete it anyway."
    ok, out = projects.act(["systemctl", "--user", "disable", "--now", f"hutkeeper-rc@{name}.service"])
    if not ok:  # else its unit would keep starting without a folder
        return False, f"Remote Control for {name} could not be switched off, nothing deleted: {out}"
    projects.stop_resumed(name)
    trash_dir().mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target, n = trash_dir() / f"{name}-{stamp}", 1
    while target.exists():  # same name twice in one second: never move into it
        target, n = trash_dir() / f"{name}-{stamp}.{n}", n + 1
    shutil.move(str(path), str(target))
    return True, f"{name} moved to the trash ({TRASH}/{target.name})."


@dataclass
class Trashed:
    entry: str          # folder name in the trash: <name>-<time>
    name: str           # original project name
    deleted: datetime | None
    size: int


def trash() -> list[Trashed]:
    out = []
    try:
        entries = [p for p in trash_dir().iterdir() if p.is_dir()]
    except OSError:
        return []
    for p in sorted(entries, key=lambda p: p.name):
        m = re.match(r"(.+)-(\d{8}-\d{6})(?:\.\d+)?$", p.name)
        name, when = (m[1], m[2]) if m else (p.name, "")
        try:
            deleted = datetime.strptime(when, "%Y%m%d-%H%M%S").astimezone(timezone.utc)
        except ValueError:
            deleted = None
        out.append(Trashed(entry=p.name, name=name, deleted=deleted, size=projects.size(p)))
    return out


def _trash_entry(entry: str) -> Path | None:
    p = trash_dir() / entry
    return p if entry and "/" not in entry and entry not in (".", "..") and p.is_dir() else None


def restore(entry: str) -> tuple[bool, str]:
    p = _trash_entry(entry)
    if p is None:
        return False, "Not in the trash."
    name = re.sub(r"-\d{8}-\d{6}(?:\.\d+)?$", "", entry)
    why = check_new_name(name)
    if why:
        return False, why
    shutil.move(str(p), str(projects.root() / name))
    return True, f"{name} restored. Remote Control stays off until you start it."


def empty_trash() -> tuple[bool, str]:
    items = trash()
    for t in items:
        shutil.rmtree(trash_dir() / t.entry)
    return True, f"Trash emptied ({len(items)} folder(s) deleted for good)."
