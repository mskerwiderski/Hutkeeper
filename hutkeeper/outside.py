"""Files from outside: Hutkeeper's Files on the internet, for a computer
without Tailscale (one at work, say).

A Tailscale node of its own, hutkeeper-files.<tailnet>.ts.net (tag:funnel,
never the machine itself), runs as the user without
root (userspace networking, hutkeeper-funnel.service) and funnels to a
second Hutkeeper process (hutkeeper-outside.service, outside_web.py) that
knows only Files and the sign-in. With HUTKEEPER_OUTSIDE_URL there is no such
node: a reverse proxy of one's own leads to that process.

A browser out there shows a code. Somebody signed in to Hutkeeper who may sign
in from outside types it there (Sign-ins), and the browser is in, as that
account: no password and no passkey is typed out there. Nobody out there can
make anything turn up in Hutkeeper, fill a list or learn which accounts there
are - what a browser asks for is kept nowhere: its code follows from the token
in its cookie and a key only this process knows (code_of).

The browser then holds a session cookie for that account, with its role. It
ends with the browser, after SESSION_HOURS at the latest, when ended there or
under Admin, or as soon as the account loses the right.

State: outside_codes (typed, not yet picked up) and outside_sessions in the
accounts' database (auth.py), codes and tokens only as hashes.
"""

import hmac
import json
import os
import re
import secrets
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from . import auth, config, projects

SESSION_HOURS = 12
CODE_MINUTES = 10
TAILSCALED = Path("/usr/sbin/tailscaled")  # as in hutkeeper-funnel.service
UNITS = ("hutkeeper-funnel.service", "hutkeeper-outside.service")
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(:\d+)?\Z")
KEY_RE = re.compile(r"^tskey-auth-[A-Za-z0-9-]{10,200}\Z")


# an account that may sign in from outside, right now
_MAY = "(SELECT name FROM accounts WHERE outside AND NOT blocked)"


# --- codes ------------------------------------------------------------------------------

_KEY = secrets.token_bytes(32)  # a restart of the process ends the codes on the screens


def new_token() -> str:
    """For the cookie of a browser that wants in."""
    return f"{int(time.time())}.{secrets.token_urlsafe(32)}"


def code_of(token: str) -> str:
    """The code a browser with this token shows; "" when its time is over."""
    made, _, rest = token.partition(".")
    if not (made.isascii() and made.isdigit() and len(made) < 12 and len(rest) == 43):
        return ""
    if not 0 <= time.time() - int(made) < CODE_MINUTES * 60:
        return ""
    code = "".join(auth.CODE[b % 32] for b in hmac.digest(_KEY, token.encode(), "sha256")[:8])
    return f"{code[:4]}-{code[4:]}"


def _plain(code: str) -> str:
    return re.sub(r"[\s-]", "", code).upper()


def allow(code: str, login: str) -> bool:
    """login typed this code: the browser that shows it is let in as login. One
    code at a time; whether a browser shows it, nobody here knows."""
    code, login = _plain(code), (login or "").strip().lower()
    if len(code) != 8 or not set(code) <= set(auth.CODE) or not auth.may_outside(login):
        return False
    with auth.db(write=True) as c:
        c.execute("DELETE FROM outside_codes WHERE account = ? OR expires < ?", (login, time.time()))
        c.execute("INSERT OR REPLACE INTO outside_codes VALUES (?, ?, ?)",
                  (auth.hash_token(code), login, time.time() + CODE_MINUTES * 60))
    return True


def enter(token: str, ip: str, agent: str) -> str:
    """The session token for a browser whose code was typed, once; else ""."""
    code = code_of(token)
    if not code:
        return ""
    cid = auth.hash_token(_plain(code))
    find = f"SELECT account FROM outside_codes WHERE id = ? AND expires > ? AND account IN {_MAY}"
    with auth.db() as c:  # asked every two seconds: look without the write lock
        if not c.execute(find, (cid, time.time())).fetchone():
            return ""
    session, now = secrets.token_urlsafe(32), time.time()
    with auth.db(write=True) as c:
        r = c.execute(find, (cid, now)).fetchone()
        if r is None:
            return ""
        c.execute("DELETE FROM outside_codes WHERE id = ?", (cid,))
        c.execute("DELETE FROM outside_sessions WHERE expires < ?", (now,))
        c.execute("INSERT INTO outside_sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (auth.hash_token(session), r["account"], ip[:64], agent[:200], now, now, now + SESSION_HOURS * 3600))
    return session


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


def units() -> tuple[str, ...]:
    return UNITS[1:] if config.outside_url() else UNITS


def address() -> str:
    """Where it is or will be, for the pages."""
    return config.outside_url().removeprefix("https://") or config.outside_host()


def enabled() -> bool:
    return all(projects.run(["systemctl", "--user", "is-enabled", u]).strip() == "enabled" for u in units())


def node() -> Node:
    """How the node is - asking tailscaled only if it runs (else the CLI waits)."""
    if config.outside_url():  # no node: whether the proxy leads here, doctor checks
        return Node(enabled(), True, "Running", address(), True)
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
    """What it needs on (and kept on after a reboot), or all of it off."""
    own = config.outside_url()
    if on and own and not URL_RE.match(own):
        return False, f"HUTKEEPER_OUTSIDE_URL={own} is not an address like https://files.example.com."
    if on and not own and not TAILSCALED.exists():
        return False, (f"Not possible: this needs Tailscale on this machine ({TAILSCALED}), or a reverse proxy of "
                       "your own and its address in HUTKEEPER_OUTSIDE_URL (docs/guide.md, Files from outside).")
    if on and own:  # it may still run from before: then the files would be at two addresses
        ok, out = projects.act(["systemctl", "--user", "disable", "--now", UNITS[0]])
        if not ok:
            return False, out
    ok, out = projects.act(["systemctl", "--user", "enable" if on else "disable", "--now", *(units() if on else UNITS)])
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
    # the key in a file (0600): the command line is there for every user of the machine to read
    with tempfile.NamedTemporaryFile("w", prefix="hutkeeper-") as f:
        f.write(key)
        f.flush()
        ok, out = _ts("up", f"--auth-key=file:{f.name}", f"--hostname={config.outside_host()}", "--accept-dns=false",
                      timeout=60)
    if not ok:
        return False, f"Signing in failed: {out.replace(key, '…')}"
    return funnel_on()


def funnel_on() -> tuple[bool, str]:
    ok, out = _ts("funnel", "--bg", f"http://127.0.0.1:{config.outside_port()}", timeout=60)
    return (True, f"{config.outside_host()} is on the internet through Funnel.") if ok else (False, f"Funnel failed: {out}")
