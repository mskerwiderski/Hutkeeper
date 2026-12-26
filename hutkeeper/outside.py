"""Files from outside: Hutkeeper's Files on the internet, for a computer
without Tailscale (one at work, say).

A Tailscale node of its own, hutkeeper-files.<tailnet>.ts.net (tag:funnel,
never the machine itself), runs as the user without
root (userspace networking, hutkeeper-funnel.service) and funnels to a
second Hutkeeper process (hutkeeper-outside.service, outside_web.py) that
knows only Files and the sign-in.

A browser out there first names an account and shows a short code. If that
account exists and may sign in from outside, the request turns up in Hutkeeper
itself for that account alone - somebody signed in there as it is what lets the
browser in: no password and no passkey is typed out there. If not, the browser
sees the very same page and waits in vain: the page is on the internet and
tells nobody which accounts there are.

The browser then holds a session cookie for that account, with its role. It
ends with the browser, after SESSION_HOURS at the latest, when ended there or
under Admin, or as soon as the account loses the right.

State: outside_requests and outside_sessions in the accounts' database
(auth.py), tokens only as hashes.
"""

import json
import os
import re
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

from . import auth, config, projects

SESSION_HOURS = 12
REQUEST_MINUTES = 5
MAX_WAITING = 20              # sign-in requests at once; more are refused
MAX_PER_LOGIN = 3             # ... for one name
MAX_PER_ADDRESS = 10          # ... and from one address within auth.Throttle.WINDOW
TAILSCALED = Path("/usr/sbin/tailscaled")  # as in hutkeeper-funnel.service
UNITS = ("hutkeeper-funnel.service", "hutkeeper-outside.service")
KEY_RE = re.compile(r"^tskey-auth-[A-Za-z0-9-]{10,200}$")


# --- sign-in requests -------------------------------------------------------------

@dataclass
class Waiting:
    id: str             # the hash of the browser's token - what Allow and Deny name
    login: str          # who it asks to be - only they may answer
    code: str
    ip: str
    agent: str
    created: float


def _open() -> float:
    """Requests from before this moment have ended."""
    return time.time() - REQUEST_MINUTES * 60


# an account that may sign in from outside, right now
_MAY = "(SELECT name FROM accounts WHERE outside AND NOT blocked)"


def ask(name: str, ip: str, agent: str, goal: str = "/files") -> tuple[str, str] | None:
    """A new request to be name, whoever that is: the browser's secret token and
    the code it shows - or None while too many wait. goal: where to once in."""
    name = name.strip().lower()[:64]
    if auth.throttle.take({f"outside|{ip}": MAX_PER_ADDRESS}):
        return None
    with auth.db(write=True) as c:
        c.execute("DELETE FROM outside_requests WHERE created < ?", (_open(),))
        n = c.execute("SELECT count(*) AS every, coalesce(sum(name = ?), 0) AS own FROM outside_requests "
                      "WHERE state = 'waiting'", (name,)).fetchone()
        if n["every"] >= MAX_WAITING or n["own"] >= MAX_PER_LOGIN:
            return None
        token, code = secrets.token_urlsafe(32), auth.random_code(2, 3)
        known = c.execute(f"SELECT 1 FROM accounts WHERE name = ? AND name IN {_MAY}", (name,)).fetchone()
        c.execute("INSERT INTO outside_requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'waiting')",
                  (auth.hash_token(token), name if known else None, name, code, ip[:64], agent[:200], goal[:2000],
                   time.time()))
    return token, code


def waiting(login: str) -> list[Waiting]:
    """The requests to be login that wait for its answer, newest first."""
    with auth.db() as c:
        return [Waiting(r["id"], r["account"], r["code"], r["ip"], r["agent"], r["created"]) for r in c.execute(
            f"SELECT * FROM outside_requests WHERE account = ? AND account IN {_MAY} AND state = 'waiting' "
            "AND created >= ? ORDER BY created DESC", ((login or "").strip().lower(), _open()))]


def answer(rid: str, allow: bool, login: str) -> bool:
    """login allows or denies one request to be them - nobody else's."""
    with auth.db(write=True) as c:
        return c.execute("UPDATE outside_requests SET state = ? WHERE id = ? AND account = ? AND state = 'waiting' "
                         "AND created >= ?", ("allowed" if allow else "denied", rid, (login or "").strip().lower(),
                                              _open())).rowcount > 0


def _request(c: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return c.execute("SELECT * FROM outside_requests WHERE id = ? AND created >= ?",
                     (auth.hash_token(token), _open())).fetchone()


def poll(token: str) -> tuple[str, str, str]:
    """What became of a browser's request: (state, session token, where to).
    Once allowed, the request turns into a session - the token goes to the
    browser, and only now."""
    with auth.db() as c:  # asked every two seconds: look without the write lock
        r = _request(c, token)
    if r is None or r["state"] == "waiting":
        return ("waiting" if r else "gone"), "", ""
    with auth.db(write=True) as c:
        r = _request(c, token)
        if r is None:
            return "gone", "", ""
        c.execute("DELETE FROM outside_requests WHERE id = ?", (r["id"],))
        may = c.execute(f"SELECT 1 FROM accounts WHERE name = ? AND name IN {_MAY}", (r["account"],)).fetchone()
        if r["state"] != "allowed" or not may:
            return "denied", "", ""
        session, now = secrets.token_urlsafe(32), time.time()
        c.execute("DELETE FROM outside_sessions WHERE expires < ?", (now,))
        c.execute("INSERT INTO outside_sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (auth.hash_token(session), r["account"], r["ip"], r["agent"], now, now, now + SESSION_HOURS * 3600))
    return "allowed", session, r["goal"]


def withdraw(token: str) -> bool:
    """The browser takes its request back while it waits - gone inside too."""
    with auth.db(write=True) as c:
        return c.execute("DELETE FROM outside_requests WHERE id = ?", (auth.hash_token(token),)).rowcount > 0


def request_of(token: str) -> tuple[str, str]:
    """(code, name) of a browser's request that still waits, else ("", "")."""
    with auth.db() as c:
        r = _request(c, token)
    return (r["code"], r["name"]) if r and r["state"] == "waiting" else ("", "")


# --- sessions --------------------------------------------------------------------------

@dataclass
class Session:
    id: str             # hash of the cookie
    login: str
    ip: str
    agent: str
    created: float
    seen: float
    expires: float


def login_of(token: str) -> str | None:
    """Whose session a cookie is, if it still runs and the account still may.
    Notes when it was last seen, at most once a minute."""
    if not token:
        return None
    sid, now = auth.hash_token(token), time.time()
    with auth.db() as c:
        r = c.execute(f"SELECT account, seen FROM outside_sessions WHERE id = ? AND expires > ? AND account IN {_MAY}",
                      (sid, now)).fetchone()
    if r is None:
        return None
    if now - r["seen"] > 60:
        with auth.db(write=True) as c:
            c.execute("UPDATE outside_sessions SET seen = ? WHERE id = ?", (now, sid))
    return r["account"]


def sessions(login: str = "") -> list[Session]:
    """The sessions running - all, or login's."""
    with auth.db() as c:
        return [Session(*r) for r in c.execute(
            "SELECT id, account, ip, agent, created, seen, expires FROM outside_sessions "
            f"WHERE expires > ? AND account IN {_MAY} AND (? = '' OR account = ?) ORDER BY created DESC",
            (time.time(), login, login))]


def end(sid: str = "", token: str = "", of: str = "") -> bool:
    """Ends one session - by its id (Sign-ins, Admin) or its cookie (Sign out);
    with neither, all of them. of: only if it is that login's (or all of its)."""
    sid = sid or (auth.hash_token(token) if token else "")
    with auth.db(write=True) as c:
        return c.execute("DELETE FROM outside_sessions WHERE (? = '' OR id = ?) AND (? = '' OR account = ?)",
                         (sid, sid, of, of)).rowcount > 0


# --- the node and the process ----------------------------------------------------------

def socket() -> Path:
    run = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(run) / "hutkeeper-funnel.sock"


def _ts(*args: str, timeout: float = 30) -> tuple[bool, str]:
    return projects.act(["tailscale", f"--socket={socket()}", *args], timeout=timeout)


@dataclass
class Node:
    on: bool            # both units enabled
    running: bool       # tailscaled answers
    state: str          # Running, NeedsLogin, ... as tailscaled says
    name: str           # its DNS name, once logged in
    funnel: bool        # funnel to the outside process is set


def enabled() -> bool:
    return all(projects.run(["systemctl", "--user", "is-enabled", u]).strip() == "enabled" for u in UNITS)


def node() -> Node:
    """How the node is - asking tailscaled only if it runs (else the CLI waits)."""
    on, out = enabled(), {"status": {}, "serve": {}}
    for what in ("status", "serve") if socket().exists() else ():
        cmd = ["tailscale", f"--socket={socket()}", *(["serve", "status"] if what == "serve" else ["status"]),
               "--json"]
        try:
            out[what] = json.loads(projects.run(cmd) or "{}")
        except ValueError:
            out[what] = {}
    st, serve = out["status"], out["serve"]
    name = str((st.get("Self") or {}).get("DNSName", "")).rstrip(".")
    return Node(on, bool(st), str(st.get("BackendState", "")), name,
                any((serve.get("AllowFunnel") or {}).values()))


def switch(on: bool) -> tuple[bool, str]:
    """Both units on (and kept on after a reboot) or off."""
    if on and not TAILSCALED.exists():
        return False, f"Not possible: this needs Tailscale on this machine ({TAILSCALED})."
    ok, out = projects.act(["systemctl", "--user", "enable" if on else "disable", "--now", *UNITS])
    if not ok:
        return False, out
    if not on:
        end()
    return True, ("Files from outside switched on." if on else
                  "Files from outside switched off - every session out there ended.")


def connect(key: str) -> tuple[bool, str]:
    """Signs the node in once with an auth key (tag:funnel) and funnels it to
    the outside process. The key is used here and kept nowhere."""
    key = key.strip()
    if not KEY_RE.match(key):
        return False, "That is no Tailscale auth key (tskey-auth-…)."
    # never the machine's DNS: the node only takes Funnel traffic in
    ok, out = _ts("up", f"--auth-key={key}", f"--hostname={config.outside_host()}", "--accept-dns=false", timeout=60)
    if not ok:
        return False, f"Signing in failed: {out.replace(key, '…')}"
    return funnel_on()


def funnel_on() -> tuple[bool, str]:
    ok, out = _ts("funnel", "--bg", f"http://127.0.0.1:{config.outside_port()}", timeout=60)
    return (True, f"{config.outside_host()} is on the internet through Funnel.") if ok else (False, f"Funnel failed: {out}")
