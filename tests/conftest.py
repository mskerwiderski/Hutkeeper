import os
import time

import pytest

os.environ["HUTKEEPER_OWNER"] = "owner@example.com"  # before auth reads it

from hutkeeper import projects  # noqa: E402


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
