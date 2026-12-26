import hashlib
import time

import pytest

from hutkeeper import auth, projects

COOKIE = "__Host-hutkeeper"


def as_(name: str, **more: str) -> dict[str, str]:
    """Headers of a browser signed in as name; the account comes from `person`."""
    return {"Cookie": f"{COOKIE}=test-{name}", **more}


def person(name: str, role: str, outside: bool = False, confirmed: bool = True) -> str:
    """An account that joined and is signed in, with the session `as_` names."""
    bad, _ = auth.create(name, role)
    assert not bad, bad
    now = time.time()
    with auth._db(write=True) as c:
        c.execute("UPDATE accounts SET joined = ?, outside = ?, password = 'scrypt$2$8$1$$' WHERE name = ?",
                  (now, int(outside), name))
        c.execute("DELETE FROM links WHERE account = ?", (name,))
        c.execute("INSERT INTO sessions VALUES (?, ?, '10.0.0.1', 'Firefox Linux', ?, ?, ?, ?)",
                  (hashlib.sha256(f"test-{name}".encode()).hexdigest(), name, now, now, now + 30 * 86400,
                   now if confirmed else 0))
    return name


@pytest.fixture(autouse=True)
def accounts(tmp_path, monkeypatch):
    """Never the real accounts: an empty store of its own for every test."""
    f = tmp_path / "accounts.db"
    monkeypatch.setenv("HUTKEEPER_ACCOUNTS", str(f))
    monkeypatch.setenv("HUTKEEPER_OUTSIDE", str(tmp_path / "outside.json"))
    monkeypatch.setattr(auth, "throttle", auth.Throttle())
    monkeypatch.setattr(auth, "_N", 2)  # scrypt without its cost
    return f


@pytest.fixture
def owner(accounts):
    return person("owner@example.com", "owner", outside=True)


@pytest.fixture(autouse=True)
def no_claude_login(monkeypatch):
    """`claude auth status` as if it said nothing - never the real Claude; a test that
    checks the login sets AUTH_TTL to 0 and fakes projects.act."""
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {}))


@pytest.fixture(autouse=True)
def claude_env(tmp_path, monkeypatch):
    """Never the real ~/.config/hutkeeper/claude.env."""
    f = tmp_path / "claude.env"
    monkeypatch.setenv("HUTKEEPER_CLAUDE_ENV", str(f))
    return f
