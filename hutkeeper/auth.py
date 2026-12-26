"""Who may use Hutkeeper.

The app listens on 127.0.0.1 only; `tailscale serve` puts it on the tailnet
and adds the caller's tailnet login as the header Tailscale-User-Login.
Tagged devices (servers, Funnel nodes) carry no login and are refused.

The owner is set in config.env (HUTKEEPER_OWNER). Further logins and their
role live in ~/.config/hutkeeper/users.json: {"users": {"<login>": "operate" |
"view"}}. A role says what a login may do; on top of it, "outside" lists the
logins that may also sign in to Files from outside the tailnet (outside.py) -
with the same role there. The owner always may.

Interim: accounts of its own, with passkeys, replace the tailnet login.
"""

import json
import os
import re
import threading
from pathlib import Path

OWNER = os.environ.get("HUTKEEPER_OWNER", "").strip().lower()  # "": nobody is
ROLES = ("operate", "view")
LOGIN_HEADER = "tailscale-user-login"


def users_file() -> Path:
    return Path(os.environ.get("HUTKEEPER_USERS",
                               Path.home() / ".config/hutkeeper/users.json"))


def _load() -> dict:
    try:
        data = json.loads(users_file().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def load_users() -> dict[str, str]:
    users = _load().get("users", {})
    return {k.lower(): v for k, v in users.items() if v in ROLES} if isinstance(users, dict) else {}


def outside_logins() -> set[str]:
    """Logins that may sign in to Files from outside - the owner always, the
    others only while they have a role."""
    listed = _load().get("outside", [])
    users = load_users()
    return ({OWNER} if OWNER else set()) | {x.lower() for x in listed if isinstance(x, str) and x.lower() in users}


def may_outside(login: str | None) -> bool:
    return bool(login) and login.strip().lower() in outside_logins()


def role_of(login: str | None) -> str | None:
    """'owner', 'operate', 'view' or None (no access)."""
    if not login:
        return None
    login = login.strip().lower()
    if OWNER and login == OWNER:
        return "owner"
    return load_users().get(login)


def can_operate(role: str | None) -> bool:
    return role in ("owner", "operate")


# --- Admin: further logins (owner only) ---------------------------------------

LOGIN_RE = re.compile(r"^[^\s@/]+@[^\s@/]+$")  # tailnet logins: name@domain, name@github


def save_users(users: dict[str, str], outside: set[str] | None = None) -> None:
    """Write atomically: a half-written file would lock everybody but the owner
    out. outside: who may sign in from outside (None: as it was)."""
    if outside is None:
        outside = outside_logins()
    f = users_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    # own name per process and thread: the Files process writes too
    tmp = f.parent / f".{f.name}.{os.getpid()}-{threading.get_ident()}.tmp"
    data = {"users": dict(sorted(users.items())), "outside": sorted(x for x in outside if x in users)}
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(f)


def set_user(login: str, role: str) -> tuple[bool, str]:
    login = login.strip().lower()
    if not LOGIN_RE.match(login):
        return False, "A tailnet login looks like name@example.com or name@github."
    if login == OWNER:
        return False, "The owner is fixed and always has full access."
    if role not in ROLES:
        return False, "Unknown role."
    users = load_users()
    users[login] = role
    save_users(users)
    return True, f"{login} may now {'operate' if role == 'operate' else 'only view'}."


def remove_user(login: str) -> tuple[bool, str]:
    login = login.strip().lower()
    users = load_users()
    if users.pop(login, None) is None:
        return False, f"{login} has no access anyway."
    save_users(users)
    return True, f"{login} removed."


def set_outside(login: str, on: bool) -> tuple[bool, str]:
    """Whether a login may sign in to Files from outside, besides its role."""
    login = login.strip().lower()
    if login == OWNER:
        return False, "The owner may always sign in from outside."
    users = load_users()
    if login not in users:
        return False, f"{login} has no access anyway."
    outside = outside_logins() - {OWNER}
    save_users(users, outside | {login} if on else outside - {login})
    return True, f"{login} may {'now' if on else 'no longer'} sign in to Files from outside."
