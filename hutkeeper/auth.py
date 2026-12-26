"""Hutkeeper's own accounts: who may come in, how they prove it, and what they may do.

One SQLite file, ~/.config/hutkeeper/accounts.db (two processes write it, see
outside.py). It keeps no secret that lets anybody in: passwords as scrypt,
the tokens of sessions and links as SHA-256, passkeys as public keys.

- An account has a name and a role: `owner` (everything), `operate`
  (everything but Admin), `view` (look only). Nobody signs up: the owner
  creates the account and passes on its one-time link (LINK_HOURS), where
  the person sets up a passkey or a password. Giving somebody access again
  is a new link; so is `hutkeeper reset-access` in the terminal.
- The first account comes from the setup page, with the code that
  `hutkeeper setup-code` prints - whoever finds a fresh Hutkeeper first must
  not become its owner.
- A session is a cookie, SESSION_DAYS from its last use. What could lock
  others out or let them in needs a confirmation not older than FRESH_MINUTES
  (pages/base.confirmed); signing in is one.
- The last owner who can sign in is never blocked, demoted or deleted.
"""

import base64
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

ROLES = ("owner", "operate", "view")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._@+-]{0,63}\Z")
SESSION_DAYS = 30
LINK_HOURS = 48
FRESH_MINUTES = 10
MIN_PASSWORD, MAX_PASSWORD = 10, 1000
CODE = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# accounts.joined: when somebody first signed in. links.account NULL: the setup code.
# accounts.ended: when it was last signed out everywhere (_end_all). outside_*: outside.py; a session out there is no session here, so it has a table of its own.
SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  name TEXT PRIMARY KEY, handle TEXT NOT NULL UNIQUE, role TEXT NOT NULL,
  outside INTEGER NOT NULL DEFAULT 0, blocked INTEGER NOT NULL DEFAULT 0,
  password TEXT, created REAL NOT NULL, joined REAL, ended REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS passkeys (
  id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
  name TEXT NOT NULL, host TEXT NOT NULL, public_key BLOB NOT NULL,
  created REAL NOT NULL, used REAL);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
  ip TEXT NOT NULL, agent TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL,
  expires REAL NOT NULL, confirmed REAL NOT NULL);
CREATE TABLE IF NOT EXISTS links (
  id TEXT PRIMARY KEY, account TEXT REFERENCES accounts(name) ON DELETE CASCADE,
  expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outside_codes (
  id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
  expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outside_sessions (
  id TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(name) ON DELETE CASCADE,
  ip TEXT NOT NULL, agent TEXT NOT NULL, created REAL NOT NULL, seen REAL NOT NULL,
  expires REAL NOT NULL);
"""
VERSION = 2


def accounts_file() -> Path:
    return Path(os.environ.get("HUTKEEPER_ACCOUNTS") or Path.home() / ".config/hutkeeper/accounts.db")


@contextmanager
def db(write: bool = False) -> Iterator[sqlite3.Connection]:
    """A connection of its own, closed at the end. write: one transaction that
    holds the write lock from the start, so what it checks stays true."""
    f = accounts_file()
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(f, os.O_CREAT | os.O_WRONLY, 0o600))  # SQLite gives -wal and -shm the same mode
    c = sqlite3.connect(f, timeout=10, isolation_level=None)
    try:
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        if c.execute("PRAGMA user_version").fetchone()[0] < VERSION:
            c.execute("PRAGMA journal_mode = WAL")
            c.executescript(SCHEMA + f"PRAGMA user_version = {VERSION};")
        if not write:
            yield c
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        c.execute("COMMIT")
    finally:
        c.close()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _norm(name: str | None) -> str:
    return (name or "").strip().lower()


# --- accounts ---------------------------------------------------------------------

@dataclass
class Account:
    name: str
    handle: str             # what a passkey knows the account by
    role: str
    outside: bool           # may also sign in to Files from outside
    blocked: bool
    password: bool          # has one
    passkeys: int
    joined: float | None
    seen: float | None      # last use of a running session
    link: float | None      # an open link: when it ends


_ACCOUNT = """SELECT a.name, a.handle, a.role, a.outside, a.blocked, a.password IS NOT NULL AS password, a.joined,
  (SELECT count(*) FROM passkeys p WHERE p.account = a.name) AS passkeys,
  (SELECT max(seen) FROM sessions s WHERE s.account = a.name) AS seen,
  (SELECT max(expires) FROM links l WHERE l.account = a.name AND l.expires > ?) AS link
  FROM accounts a"""


def _account(r: sqlite3.Row) -> Account:
    return Account(**{**dict(r), **{k: bool(r[k]) for k in ("outside", "blocked", "password")}})


def accounts() -> list[Account]:
    with db() as c:
        return [_account(r) for r in c.execute(f"{_ACCOUNT} ORDER BY a.name", (time.time(),))]


def account(name: str | None) -> Account | None:
    with db() as c:
        r = c.execute(f"{_ACCOUNT} WHERE a.name = ?", (time.time(), _norm(name))).fetchone()
    return _account(r) if r else None


def role_of(name: str | None) -> str | None:
    """'owner', 'operate', 'view' or None (no access)."""
    if not name:
        return None
    with db() as c:
        r = c.execute("SELECT role FROM accounts WHERE name = ? AND NOT blocked", (_norm(name),)).fetchone()
    return r["role"] if r else None


def can_operate(role: str | None) -> bool:
    return role in ("owner", "operate")


def may_outside(name: str | None) -> bool:
    with db() as c:
        return c.execute("SELECT 1 FROM accounts WHERE name = ? AND outside AND NOT blocked",
                         (_norm(name),)).fetchone() is not None


def _other_owner(c: sqlite3.Connection, name: str) -> bool:
    """An owner besides name who can sign in - else name has to stay one."""
    return c.execute("SELECT 1 FROM accounts a WHERE role = 'owner' AND NOT blocked AND name != ? AND "
                     "(password IS NOT NULL OR EXISTS (SELECT 1 FROM passkeys WHERE account = a.name))",
                     (name,)).fetchone() is not None


def _change(name: str, sql: str, *values: object, always: bool = False) -> str:
    """Runs sql (its last ? is the name) on one account; what went wrong, or ''.
    always: also on the last owner."""
    with db(write=True) as c:
        r = c.execute("SELECT role FROM accounts WHERE name = ?", (name,)).fetchone()
        if r is None:
            return f"There is no account {name}."
        if r["role"] == "owner" and not always and not _other_owner(c, name):
            return f"{name} is the only owner who can sign in - make somebody else owner first."
        c.execute(sql, (*values, name))
    return ""


def create(name: str, role: str) -> tuple[str, str]:
    """A new account and its one-time link: (what went wrong, token)."""
    name = _norm(name)
    if not NAME_RE.match(name):
        return "A name has letters, digits and . _ @ + - (at most 64), such as anna or anna@example.com.", ""
    if role not in ROLES:
        return "Unknown role.", ""
    with db(write=True) as c:
        if c.execute("SELECT 1 FROM accounts WHERE name = ?", (name,)).fetchone():
            return f"There is an account {name} already.", ""
        c.execute("INSERT INTO accounts (name, handle, role, created) VALUES (?, ?, ?, ?)",
                  (name, secrets.token_hex(32), role, time.time()))
        return "", _new_link(c, name)


def set_role(name: str, role: str) -> tuple[bool, str]:
    name = _norm(name)
    if role not in ROLES:
        return False, "Unknown role."
    bad = _change(name, "UPDATE accounts SET role = ? WHERE name = ?", role, always=role == "owner")
    what = {"owner": "is an owner now", "operate": "may now operate", "view": "may now only view"}[role]
    return not bad, bad or f"{name} {what}."


def set_outside(name: str, on: bool) -> tuple[bool, str]:
    """Whether an account may sign in to Files from outside, besides its role."""
    name = _norm(name)
    bad = _change(name, "UPDATE accounts SET outside = ? WHERE name = ?", int(on), always=True)
    if not bad and not on:
        with db(write=True) as c:
            _end_outside(c, name)
    return not bad, bad or f"{name} may {'now' if on else 'no longer'} sign in to Files from outside."


def set_blocked(name: str, on: bool) -> tuple[bool, str]:
    """A blocked account keeps its passkeys and password but is out at once."""
    name = _norm(name)
    bad = _change(name, "UPDATE accounts SET blocked = ? WHERE name = ?", int(on), always=not on)
    if not bad and on:
        end_sessions(name)
    return not bad, bad or f"{name} is {'blocked and signed out everywhere' if on else 'no longer blocked'}."


def delete(name: str) -> tuple[bool, str]:
    name = _norm(name)
    bad = _change(name, "DELETE FROM accounts WHERE name = ?")
    return not bad, bad or f"{name} deleted."


# --- one-time links and the setup code ------------------------------------------------

def _new_link(c: sqlite3.Connection, name: str) -> str:
    """The account's one open link; an earlier one ends."""
    token = secrets.token_urlsafe(32)
    c.execute("DELETE FROM links WHERE account = ? OR expires < ?", (name, time.time()))
    c.execute("INSERT INTO links VALUES (?, ?, ?)", (hash_token(token), name, time.time() + LINK_HOURS * 3600))
    return token


def reset_access(name: str) -> tuple[str, str]:
    """Passkeys, password and sessions gone, a new link instead: (what went
    wrong, token). Also unblocks. The way back in for somebody locked out."""
    name = _norm(name)
    with db(write=True) as c:
        if not c.execute("UPDATE accounts SET password = NULL, blocked = 0 WHERE name = ?", (name,)).rowcount:
            return f"There is no account {name}.", ""
        c.execute("DELETE FROM passkeys WHERE account = ?", (name,))
        _end_all(c, name)
        return "", _new_link(c, name)


def link_account(token: str) -> Account | None:
    """Whose link this is, while it is open."""
    with db() as c:
        r = c.execute("SELECT account FROM links WHERE id = ? AND account IS NOT NULL AND expires > ?",
                      (hash_token(token), time.time())).fetchone()
    a = account(r["account"]) if r else None
    return a if a and not a.blocked else None


def _use_link(c: sqlite3.Connection, token: str) -> str | None:
    """Ends the link inside the caller's transaction: only one can use it."""
    r = c.execute("SELECT l.account FROM links l JOIN accounts a ON a.name = l.account "
                  "WHERE l.id = ? AND l.expires > ? AND NOT a.blocked", (hash_token(token), time.time())).fetchone()
    if r is None:
        return None
    c.execute("DELETE FROM links WHERE id = ?", (hash_token(token),))
    return r["account"]


def needs_setup() -> bool:
    """Nobody ever signed in here."""
    with db() as c:
        return c.execute("SELECT 1 FROM accounts WHERE joined IS NOT NULL").fetchone() is None


def random_code(groups: int, length: int) -> str:
    """To read off one screen and compare or type on another: no 0/O, 1/I."""
    return "-".join("".join(secrets.choice(CODE) for _ in range(length)) for _ in range(groups))


def setup_code() -> str:
    """A new code for the setup page, for the terminal; an earlier one ends."""
    code = random_code(3, 4)
    with db(write=True) as c:
        c.execute("DELETE FROM links WHERE account IS NULL")
        c.execute("INSERT INTO links VALUES (?, NULL, ?)",
                  (hash_token(code.replace("-", "")), time.time() + LINK_HOURS * 3600))
    return code


def set_up(code: str, name: str, ip: str) -> tuple[str, str]:
    """The first account, the owner: (what went wrong, token of its link). The
    code stays good until somebody has signed in, so a setup that was broken
    off can start over."""
    wait = throttle.take({f"setup|{network(ip)}": 10})
    if wait:
        return f"Too many attempts - try again in {wait} minutes.", ""
    if not NAME_RE.match(_norm(name)):
        return create(name, "owner")
    with db(write=True) as c:
        if c.execute("SELECT 1 FROM accounts WHERE joined IS NOT NULL").fetchone():
            return "Hutkeeper is set up already.", ""
        if not c.execute("SELECT 1 FROM links WHERE id = ? AND account IS NULL AND expires > ?",
                         (hash_token(re.sub(r"[\s-]", "", code).upper()), time.time())).fetchone():
            return "That is not the code. A new one: hutkeeper setup-code", ""
        c.execute("DELETE FROM accounts")
    bad, token = create(name, "owner")
    if not bad:
        set_outside(name, True)
    return bad, token


def _joined(c: sqlite3.Connection, name: str) -> None:
    c.execute("UPDATE accounts SET joined = coalesce(joined, ?) WHERE name = ?", (time.time(), name))
    c.execute("DELETE FROM links WHERE account IS NULL")  # the setup code has done its work


# --- passwords -------------------------------------------------------------------------

_N, _R, _P = 2 ** 15, 8, 3            # 32 MB and about 0.25 s on a Raspberry Pi 5
_scrypt_slots = threading.Semaphore(2)  # so that a burst of sign-ins cannot fill the memory
_checks = threading.Semaphore(8)        # ... nor all threads, which every page needs


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    with _scrypt_slots:
        return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=2 ** 20 + 256 * n * r, dklen=32)


def _stored(salt: bytes, digest: bytes) -> str:
    return f"scrypt${_N}${_R}${_P}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return _stored(salt, _scrypt(password, salt, _N, _R, _P))


def _matches(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, base64.b64decode(salt), int(n), int(r), int(p)),
                               base64.b64decode(digest))


def network(ip: str) -> str:
    """What one browser can call its own: an IPv4 address, but a whole /64 of IPv6."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if a.version == 4:
        return str(a)
    return str(a.ipv4_mapped or ipaddress.ip_network((a.packed[:8] + bytes(8), 64)))


class Throttle:
    """Counts attempts per key within WINDOW seconds, before they are checked.
    In memory: a restart forgets them."""
    WINDOW = 900

    def __init__(self) -> None:
        self._at: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def take(self, limits: dict[str, int]) -> int:
        """Notes one attempt under each key; if one is full, none, and the minutes to wait."""
        now = time.monotonic()
        with self._lock:
            self._at = {k: live for k, v in self._at.items() if (live := [t for t in v if now - t < self.WINDOW])}
            full = [self._at[k][0] for k, limit in limits.items() if len(self._at.get(k, [])) >= limit]
            if full:
                return int((self.WINDOW - (now - max(full))) // 60) + 1
            for k in limits:
                self._at.setdefault(k, []).append(now)
        return 0

    def forget(self, keys: dict[str, int]) -> None:
        with self._lock:
            for k in keys:
                self._at.pop(k, None)


throttle = Throttle()


def check_password(name: str, password: str, ip: str, session: str = "") -> tuple[bool, str]:
    """(right?, what to say). Neither the answer nor its time tells whether the
    name exists. The limit per name alone is higher: it stops guessing from
    many addresses, but one address alone cannot lock somebody out.
    session: it asks for a confirmation, which attempts elsewhere never lock."""
    if not _checks.acquire(blocking=False):
        return False, "Too many people sign in right now - try again in a moment."
    try:
        return _check_password(_norm(name), password, network(ip), session)
    finally:
        _checks.release()


def _check_password(name: str, password: str, ip: str, session: str) -> tuple[bool, str]:
    keys = {f"pw|{name[:65]}|{ip}": 5, f"pw-ip|{ip}": 20, f"pw-name|{name[:65]}": 50}
    if session:
        keys = {f"pw-confirm|{session}": 10}
    wait = throttle.take(keys)
    if wait:
        return False, f"Too many attempts - try again in {wait} minutes, or use a passkey."
    with db() as c:
        r = c.execute("SELECT password FROM accounts WHERE name = ? AND NOT blocked", (name,)).fetchone()
    stored = r["password"] if r else None
    if not _matches(password[:MAX_PASSWORD], stored or _stored(bytes(16), bytes(32))) or not stored:
        return False, "Name or password is wrong."
    throttle.forget(keys)
    return True, ""


def password_problem(password: str, again: str) -> str:
    if password != again:
        return "The two passwords differ."
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        return f"A password has at least {MIN_PASSWORD} characters."
    return ""


def set_password(name: str, password: str, keep: str) -> None:
    """Everywhere else the account is signed out; keep: the session that stays."""
    stored = hash_password(password)
    with db(write=True) as c:
        c.execute("UPDATE accounts SET password = ? WHERE name = ?", (stored, _norm(name)))
    end_sessions(name, but=keep)


def drop_password(name: str, keep: str) -> tuple[bool, str]:
    """Passkeys only from now on. Signs out as set_password does."""
    with db(write=True) as c:
        n = c.execute("UPDATE accounts SET password = NULL WHERE name = ? AND EXISTS "
                      "(SELECT 1 FROM passkeys WHERE account = accounts.name)", (_norm(name),)).rowcount
        if n:
            _end_all(c, _norm(name), keep)
    return (True, "Password switched off - every other browser is signed out.") if n else (False, "Add a passkey first - else you could not sign in.")


def join_with_password(token: str, password: str) -> str | None:
    """Uses the link: the account that now has this password."""
    if link_account(token) is None:
        return None
    stored = hash_password(password)
    with db(write=True) as c:
        name = _use_link(c, token)
        if name:
            c.execute("UPDATE accounts SET password = ? WHERE name = ?", (stored, name))
            _joined(c, name)
    return name


# --- passkeys (made and checked in passkeys.py) ----------------------------------------------

@dataclass
class Passkey:
    id: str                 # as the browser names it, base64url
    account: str
    name: str
    host: str               # the address it works at
    public_key: bytes
    created: float
    used: float | None


def passkeys(name: str) -> list[Passkey]:
    with db() as c:
        return [Passkey(**dict(r)) for r in c.execute("SELECT * FROM passkeys WHERE account = ? ORDER BY created",
                                                      (_norm(name),))]


def passkey(pid: str) -> Passkey | None:
    """Of an account that is not blocked."""
    with db() as c:
        r = c.execute("SELECT p.* FROM passkeys p JOIN accounts a ON a.name = p.account "
                      "WHERE p.id = ? AND NOT a.blocked", (pid,)).fetchone()
    return Passkey(**dict(r)) if r else None


def _insert_passkey(c: sqlite3.Connection, name: str, pid: str, label: str, host: str, public_key: bytes) -> None:
    now = time.time()
    c.execute("INSERT INTO passkeys VALUES (?, ?, ?, ?, ?, ?, ?)",
              (pid, name, " ".join(label.split())[:60] or "Passkey", host, public_key, now, now))


def add_passkey(name: str, pid: str, label: str, host: str, public_key: bytes) -> None:
    with db(write=True) as c:
        _insert_passkey(c, _norm(name), pid, label, host, public_key)


def join_with_passkey(token: str, pid: str, label: str, host: str, public_key: bytes) -> str | None:
    """Uses the link: the account that now has this passkey."""
    with db(write=True) as c:
        name = _use_link(c, token)
        if name:
            _insert_passkey(c, name, pid, label, host, public_key)
            _joined(c, name)
    return name


def passkey_used(pid: str) -> None:
    with db(write=True) as c:
        c.execute("UPDATE passkeys SET used = ? WHERE id = ?", (time.time(), pid))


def drop_passkey(name: str, pid: str, keep: str) -> tuple[bool, str]:
    """Signs out everywhere but in the session keep: a lost phone must not stay in."""
    name = _norm(name)
    with db(write=True) as c:
        left = c.execute("SELECT (SELECT count(*) FROM passkeys WHERE account = a.name AND id != ?) "
                         "+ (password IS NOT NULL) AS n FROM accounts a WHERE name = ?", (pid, name)).fetchone()
        if not left or not left["n"]:
            return False, "That is your only way in - add another passkey or a password first."
        n = c.execute("DELETE FROM passkeys WHERE id = ? AND account = ?", (pid, name)).rowcount
        if n:
            _end_all(c, name, keep)
    return (True, "Passkey deleted here, and every other browser signed out. Your device may still offer it - "
                  "delete it there too.") if n else (
        False, "No such passkey.")


# --- sessions ---------------------------------------------------------------------------------

@dataclass
class Session:
    id: str                 # hash of the cookie
    account: str
    ip: str
    agent: str
    created: float
    seen: float
    expires: float
    confirmed: float

    @property
    def fresh(self) -> bool:
        return time.time() - self.confirmed < FRESH_MINUTES * 60


def start_session(name: str, ip: str, agent: str, since: float | None = None) -> str:
    """Signs an account in: the token for its cookie. since: when it began to
    prove who it is - "" if the account was signed out everywhere after that."""
    token, now = secrets.token_urlsafe(32), time.time()
    with db(write=True) as c:
        if not c.execute("SELECT 1 FROM accounts WHERE name = ? AND NOT blocked AND ended <= ?",
                         (_norm(name), now if since is None else since)).fetchone():
            return ""
        c.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        c.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (hash_token(token), _norm(name), ip[:64], agent[:300], now, now, now + SESSION_DAYS * 86400, now))
    return token


def session_of(token: str, ip: str = "") -> tuple[Session | None, bool]:
    """Whose session a cookie is, and whether the cookie wants renewing. Notes
    the last use once a minute, and once a day puts the end off again."""
    if not token:
        return None, False
    now = time.time()
    with db() as c:
        r = c.execute("SELECT s.* FROM sessions s JOIN accounts a ON a.name = s.account "
                      "WHERE s.id = ? AND s.expires > ? AND NOT a.blocked", (hash_token(token), now)).fetchone()
    if r is None:
        return None, False
    s = Session(**dict(r))
    renew = s.expires - now < (SESSION_DAYS - 1) * 86400
    if renew or now - s.seen > 60:
        s.seen, s.ip = now, ip[:64] or s.ip
        s.expires = now + SESSION_DAYS * 86400 if renew else s.expires
        with db(write=True) as c:
            c.execute("UPDATE sessions SET seen = ?, ip = ?, expires = ? WHERE id = ?", (s.seen, s.ip, s.expires, s.id))
    return s, renew


def confirm_session(s: Session) -> None:
    s.confirmed = time.time()
    with db(write=True) as c:
        c.execute("UPDATE sessions SET confirmed = ? WHERE id = ?", (s.confirmed, s.id))


def sessions(name: str) -> list[Session]:
    with db() as c:
        return [Session(**dict(r)) for r in c.execute(
            "SELECT * FROM sessions WHERE account = ? AND expires > ? ORDER BY seen DESC", (_norm(name), time.time()))]


def end_session(sid: str, of: str) -> bool:
    with db(write=True) as c:
        return c.execute("DELETE FROM sessions WHERE id = ? AND account = ?", (sid, _norm(of))).rowcount > 0


def end_sessions(name: str, but: str = "") -> None:
    """All of an account's, also those from outside; but: one that stays."""
    with db(write=True) as c:
        _end_all(c, _norm(name), but)


def _end_all(c: sqlite3.Connection, name: str, but: str = "") -> None:
    """... inside the caller's transaction. A sign-in under way then fails, too (start_session)."""
    c.execute("DELETE FROM sessions WHERE account = ? AND id != ?", (name, but))
    c.execute("UPDATE accounts SET ended = ? WHERE name = ?", (time.time(), name))
    _end_outside(c, name)


def _end_outside(c: sqlite3.Connection, name: str) -> None:
    """The account's browsers out there, and the code it typed for the next one."""
    c.execute("DELETE FROM outside_sessions WHERE account = ?", (name,))
    c.execute("DELETE FROM outside_codes WHERE account = ?", (name,))
