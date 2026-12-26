import os

import pytest
from starlette.testclient import TestClient

from hutkeeper import auth, claudeenv, plugins, projects, web

ORIGIN = {"Origin": "http://testserver"}
OWNER = {"Tailscale-User-Login": "owner@example.com", **ORIGIN}


def test_no_file_means_machine_zone(claude_env):
    assert claudeenv.zone() is None and claudeenv.changed() == 0
    assert claudeenv.machine_zone()


def test_set_zone_writes_tz_line(claude_env):
    ok, msg = claudeenv.set_zone(" America/New_York ")
    assert ok and "America/New_York" in msg
    assert "TZ=America/New_York\n" in claude_env.read_text()
    assert claudeenv.zone() == "America/New_York"


def test_back_to_machine_zone_keeps_the_file(claude_env):
    claudeenv.set_zone("Asia/Tokyo")
    assert claudeenv.set_zone("")[0]
    # still there: its mtime marks the projects that run on the old zone
    assert claude_env.exists() and "TZ=" not in claude_env.read_text()
    assert claudeenv.zone() is None and claudeenv.changed() > 0


def test_unknown_zone_refused(claude_env):
    for z in ("Mars/Olympus", "../../etc/passwd", "Europe/Berlin\nPATH=/tmp"):
        assert not claudeenv.set_zone(z)[0]
    assert not claude_env.exists()


def test_same_zone_does_not_mark_projects(claude_env):
    claudeenv.set_zone("Asia/Tokyo")
    os.utime(claude_env, (100, 100))
    assert claudeenv.set_zone("Asia/Tokyo")[0]
    assert claudeenv.changed() == 100


def test_zone_change_marks_running_projects(claude_env, monkeypatch):
    monkeypatch.setattr(plugins, "installed", lambda: [])
    claudeenv.set_zone("Asia/Tokyo")
    os.utime(claude_env, (200, 200))
    assert plugins.restart_since() == 200
    assert plugins.needs_restart(projects.Remote(active=True, started=100), plugins.restart_since())


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HUTKEEPER_USERS", str(tmp_path / "users.json"))
    monkeypatch.setattr(plugins, "installed", lambda: [])
    return TestClient(web.app)


def test_owner_sets_zone_on_admin_page(client, claude_env):
    assert "Claude's time zone" in client.get("/admin", headers=OWNER).text
    r = client.post("/admin/timezone", data={"zone": "Asia/Tokyo"}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and claudeenv.zone() == "Asia/Tokyo"
    assert "<option selected>Asia/Tokyo</option>" in client.get("/admin", headers=OWNER).text


def test_only_owner_sets_zone(client, claude_env):
    auth.set_user("op@example.com", "operate")
    r = client.post("/admin/timezone", data={"zone": "Asia/Tokyo"},
                    headers={"Tailscale-User-Login": "op@example.com", **ORIGIN})
    assert r.status_code == 403 and claudeenv.zone() is None
    r = client.post("/admin/timezone", data={"zone": "Asia/Tokyo"},
                    headers={"Tailscale-User-Login": "owner@example.com"})  # no Origin
    assert r.status_code == 403 and claudeenv.zone() is None
