"""Files from outside: Hutkeeper's Files on the internet, for a computer
without Tailscale (one at work, say).

A Tailscale node of its own, hutkeeper-files.<tailnet>.ts.net (tag:funnel,
never the machine itself), runs as the user without
root (userspace networking, hutkeeper-funnel.service) and funnels to a
second Hutkeeper process (hutkeeper-outside.service, outside_web.py) that
knows only Files and the sign-in.

Funnel traffic carries no tailnet login. So a browser out there first names
a login; if that one may sign in from outside (auth.may_outside), it shows a
short code, and the request turns up in Hutkeeper in the tailnet for that
login alone - its owner's Tailscale identity is what lets the browser in.
The browser then holds a session cookie for that login, with its role. It
ends with the browser, after SESSION_HOURS at the latest, when ended there or
under Admin, or as soon as the login loses the right.

State: ~/.config/hutkeeper/outside.json, written under a lock, atomically.
It keeps only SHA-256 hashes of the browsers' tokens: the file lets nobody in.
"""

import fcntl
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from . import config, projects

PORT = 8791                   # the outside process, on 127.0.0.1 only
SESSION_HOURS = 12
REQUEST_MINUTES = 5
MAX_WAITING = 5               # sign-in requests at once; more are refused
MAX_PER_LOGIN = 3             # ... and for one login
UNITS = ("hutkeeper-funnel.service", "hutkeeper-outside.service")
_CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
KEY_RE = re.compile(r"^tskey-auth-[A-Za-z0-9-]{10,200}$")


def state_file() -> Path:
    return Path(os.environ.get("HUTKEEPER_OUTSIDE",
                               Path.home() / ".config/hutkeeper/outside.json"))


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@contextmanager
def _state(write: bool = True) -> Iterator[dict]:
    """The state, locked against the other process; written back on exit."""
    f = state_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    with open(f.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if write else fcntl.LOCK_SH)
        try:
            data = json.loads(f.read_text())
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("requests", {})
        data.setdefault("sessions", {})
        now = time.time()
        data["requests"] = {k: v for k, v in data["requests"].items()
                            if now - v.get("created", 0) < REQUEST_MINUTES * 60}
        data["sessions"] = {k: v for k, v in data["sessions"].items() if v.get("expires", 0) > now}
        yield data
        if write:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n")
            os.chmod(tmp, 0o600)
            tmp.replace(f)


# --- sign-in requests -------------------------------------------------------------

@dataclass
class Waiting:
    id: str             # the hash of the browser's token - what Allow and Deny name
    login: str          # who it asks to be - only they may answer
    code: str
    ip: str
    agent: str
    created: float


def ask(login: str, ip: str, agent: str) -> tuple[str, str] | None:
    """A new request to be login: the browser's secret token and the code it
    shows - or None while too many wait. Whether login may: auth.may_outside."""
    login = login.strip().lower()
    with _state() as data:
        waits = [r for r in data["requests"].values() if r["state"] == "waiting"]
        if len(waits) >= MAX_WAITING or sum(r.get("login") == login for r in waits) >= MAX_PER_LOGIN:
            return None
        token = secrets.token_urlsafe(32)
        code = "".join(secrets.choice(_CODE) for _ in range(6))
        code = f"{code[:3]}-{code[3:]}"
        data["requests"][_hash(token)] = {"login": login, "code": code, "ip": ip[:64], "agent": agent[:200],
                                          "created": time.time(), "state": "waiting"}
    return token, code


def waiting(login: str) -> list[Waiting]:
    """The requests to be login that wait for its answer, newest first."""
    login = (login or "").strip().lower()
    with _state(write=False) as data:
        out = [Waiting(k, v["login"], v["code"], v.get("ip", ""), v.get("agent", ""), v["created"])
               for k, v in data["requests"].items() if v.get("state") == "waiting" and v.get("login") == login]
    return sorted(out, key=lambda w: w.created, reverse=True)


def answer(rid: str, allow: bool, login: str) -> bool:
    """login allows or denies one request to be them - nobody else's."""
    with _state() as data:
        r = data["requests"].get(rid)
        if not r or r["state"] != "waiting" or r.get("login") != (login or "").strip().lower():
            return False
        r["state"] = "allowed" if allow else "denied"
    return True


def poll(token: str) -> tuple[str, str]:
    """What became of a browser's request: (state, session token). Once
    allowed, the request turns into a session - the token goes to the
    browser, and only now."""
    with _state() as data:
        r = data["requests"].get(_hash(token)) if token else None
        if r is None:
            return "gone", ""
        if r["state"] != "allowed":
            if r["state"] == "denied":
                del data["requests"][_hash(token)]
            return r["state"], ""
        del data["requests"][_hash(token)]
        session = secrets.token_urlsafe(32)
        now = time.time()
        data["sessions"][_hash(session)] = {"login": r["login"], "ip": r.get("ip", ""), "agent": r.get("agent", ""),
                                            "created": now, "seen": now, "expires": now + SESSION_HOURS * 3600}
    return "allowed", session


def withdraw(token: str) -> bool:
    """The browser takes its request back while it waits - gone in the tailnet too."""
    if not token:
        return False
    with _state() as data:
        return data["requests"].pop(_hash(token), None) is not None


def request_of(token: str) -> tuple[str, str]:
    """(code, login) of a browser's request that still waits, else ("", "")."""
    with _state(write=False) as data:
        r = data["requests"].get(_hash(token)) if token else None
    return (r["code"], r["login"]) if r and r["state"] == "waiting" else ("", "")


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
    """Whose session a cookie is, if it still runs. Notes when it was last
    seen, at most once a minute."""
    if not token:
        return None
    sid, now = _hash(token), time.time()
    with _state(write=False) as data:
        s = data["sessions"].get(sid)
    if s is None:
        return None
    if now - s.get("seen", 0) > 60:
        with _state() as data:
            if sid in data["sessions"]:
                data["sessions"][sid]["seen"] = now
    return s["login"]


def sessions(login: str = "") -> list[Session]:
    """The sessions running - all, or login's."""
    with _state(write=False) as data:
        out = [Session(k, v["login"], v.get("ip", ""), v.get("agent", ""), v["created"],
                       v.get("seen", v["created"]), v["expires"]) for k, v in data["sessions"].items()
               if not login or v["login"] == login.strip().lower()]
    return sorted(out, key=lambda s: s.created, reverse=True)


def end(sid: str = "", token: str = "", of: str = "") -> bool:
    """Ends one session - by its id (Sign-ins, Admin) or its cookie (Sign out);
    with neither, all of them. of: only if it is that login's (or all of its)."""
    of = of.strip().lower()
    with _state() as data:
        if not sid and not token:
            keep = {k: v for k, v in data["sessions"].items() if of and v["login"] != of}
            n, data["sessions"] = len(data["sessions"]) - len(keep), keep
            return n > 0
        key = sid or _hash(token)
        if of and data["sessions"].get(key, {}).get("login") != of:
            return False
        return data["sessions"].pop(key, None) is not None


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
    ok, out = _ts("funnel", "--bg", f"http://127.0.0.1:{PORT}", timeout=60)
    return (True, f"{config.outside_host()} is on the internet through Funnel.") if ok else (False, f"Funnel failed: {out}")
