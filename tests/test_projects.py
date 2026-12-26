import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from hutkeeper import config, projects
from hutkeeper.pages import base, overview

PANE_RUNNING = """·✔︎· Connected · Alpha · main
    Capacity: 2/32 · New sessions will be created in the current directory
    Test Remote Control
    Fix the backup
Continue coding in the Claude mobile app or https://claude.ai/code?environment=e
nv_0119tELaHzS8Ens523c6EBLE
"""

PANE_IDLE = """·✔︎· Ready · Beta · main
    Capacity: 0/32 · New sessions will be created in the current directory
Code anywhere with the Claude mobile app or https://claude.ai/code?environment=e
"""


def test_parse_pane_running_sessions():
    assert projects.parse_pane(PANE_RUNNING) == (
        "Connected", 2, 32, ["Test Remote Control", "Fix the backup"])


def test_parse_pane_idle_and_empty():
    assert projects.parse_pane(PANE_IDLE) == ("Ready", 0, 32, [])
    assert projects.parse_pane("") == ("", 0, 0, [])


def test_parse_porcelain():
    g = projects.parse_porcelain(
        "# branch.oid abc\n# branch.head main\n# branch.upstream origin/main\n"
        "# branch.ab +2 -1\n1 .M N... 100644 100644 100644 a b README.md\n? new.txt\n")
    assert (g.branch, g.upstream, g.ahead, g.behind, g.changes) == ("main", "origin/main", 2, 1, 2)


def test_parse_porcelain_no_upstream():
    g = projects.parse_porcelain("# branch.oid (initial)\n# branch.head main\n")
    assert (g.branch, g.upstream, g.changes) == ("main", "", 0)


def test_valid_name():
    for ok in ("Alpha", "my-config", "Some.Server", "a_b"):
        assert projects.valid_name(ok)
    for bad in ("", ".", "..", ".hidden", "a/b", "../x", "x y", "-rf", "ä"):
        assert not projects.valid_name(bad)


def test_project_names_skip_files_and_hidden(tmp_path, monkeypatch):
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path))
    for d in ("B", "a", ".trash"):
        (tmp_path / d).mkdir()
    (tmp_path / "file.txt").write_text("x")
    assert projects.project_names() == ["a", "B"]


def test_history_counts_nonempty_transcripts(tmp_path, monkeypatch):
    monkeypatch.setattr(projects.Path, "home", lambda: tmp_path)
    d = tmp_path / ".claude/projects/-home-user-Projects-X"
    d.mkdir(parents=True)
    (d / "a.jsonl").write_text("{}")
    (d / "b.jsonl").write_text("")
    count, last = projects.history(projects.Path("/home/user/Projects/X"))
    assert count == 1 and last is not None


def test_ago_and_size():
    now = datetime(2026, 10, 8, 12, tzinfo=timezone.utc)
    assert base.ago(None) == "–"
    assert base.ago(now - timedelta(seconds=30), now) == "just now"
    assert base.ago(now - timedelta(hours=3), now) == "3 h ago"
    assert base.ago(now - timedelta(days=2), now) == "2 d ago"
    assert base.human_size(512) == "512 B"
    assert base.human_size(3 * 1024 ** 3) == "3.0 GB"


def test_logged_out_only_on_a_clear_answer(monkeypatch):
    monkeypatch.setattr(projects, "AUTH_TTL", 0)
    for answer, expected in [
        ((False, '{"loggedIn": false, "authMethod": "none"}'), True),
        ((True, '{"loggedIn": true, "authMethod": "claude.ai"}'), False),
        ((False, "claude: command not found"), False),
        ((True, "[]"), False),
        ((True, '{"authMethod": "none"}'), False),
    ]:
        monkeypatch.setattr(projects, "act", lambda cmd, answer=answer, **kw: answer)
        assert projects.logged_out() is expected, answer


def test_restart_loop_needs_waiting_and_repeats(monkeypatch):
    for out, expected in [
        ("NRestarts=158\nSubState=auto-restart\n", True),
        ("NRestarts=3\nSubState=auto-restart\n", True),
        ("NRestarts=2\nSubState=auto-restart\n", False),
        ("NRestarts=158\nSubState=running\n", False),
        ("", False),
    ]:
        monkeypatch.setattr(projects, "run", lambda cmd, out=out, **kw: out)
        assert projects.restart_loop("hutkeeper-rc@A") is expected, out


def _project(name, looping=False):
    return SimpleNamespace(name=name, remote=projects.Remote(enabled=True, looping=looping))


def test_health_notice():
    assert overview.health_notice([_project("A")], False) == ""
    login = overview.health_notice([_project("A")], True)
    assert "not signed in" in login and "claude auth login" in login and "restarting" not in login
    loop = overview.health_notice([_project("A", True), _project("B"), _project("C", True)], False)
    assert "A, C" in loop and "B" not in loop.split("restarting")[1] and "not signed in" not in loop


def test_remote_cell_names_the_loop():
    assert "restart loop" in overview.remote_cell(projects.Remote(enabled=True, looping=True))
    assert "stopped" in overview.remote_cell(projects.Remote(enabled=True))


def test_actions_in_a_restart_loop_offer_only_stop():
    remote = projects.Remote(enabled=True, trusted=True, looping=True, resumed=["old session"])
    cell = overview.actions_cell(SimpleNamespace(name="A", remote=remote), False)
    assert "Stop" in cell and "1 resumed session(s) of A will end" in cell
    assert "Start" not in cell and "Delete" not in cell and "Restart" not in cell


def test_actions_of_a_stopped_project_stay():
    remote = projects.Remote(enabled=True, trusted=True)
    cell = overview.actions_cell(SimpleNamespace(name="A", remote=remote), False)
    assert "Start" in cell and "Delete" in cell and "Stop" not in cell


SHOW = """NRestarts=158
Id=hutkeeper-rc@looping.service
SubState=auto-restart

NRestarts=158
Id=hutkeeper-rc@recovered.service
SubState=running

NRestarts=1
Id=hutkeeper-rc@once.service
SubState=auto-restart
"""


def test_looping_units_reads_every_instance(monkeypatch):
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: SHOW)
    assert projects.looping_units() == ["looping"]
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "")
    assert projects.looping_units() == []


def test_write_health(tmp_path, monkeypatch):
    monkeypatch.setattr(projects.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(projects, "logged_out", lambda: True)
    monkeypatch.setattr(projects, "looping_units", lambda: ["A"])
    projects.write_health()
    assert json.loads(config.status_file().read_text()) == {
        "logged_out": True, "looping": ["A"], "unconnected": [], "problems": {}}
    assert [p.name for p in config.status_file().parent.iterdir()] == ["status.json"]


def test_problems_name_a_lost_server_and_a_login_about_to_end(monkeypatch):
    monkeypatch.setattr(projects, "disconnected_servers", lambda: [("A", "Disconnected")])
    soon = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {"loggedIn": True, "loginExpiresAt": soon}))
    p = projects.problems()
    assert p["rc-down:A"] == "Remote Control of A has lost the app (disconnected)"
    assert "expires in 2 day(s)" in p["login-expiry"]
    later = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {"loggedIn": True, "loginExpiresAt": later}))
    assert "login-expiry" not in projects.problems()


def test_dropped_takes_the_last_word_of_the_terminal():
    lost = "● Remote Control disconnected — OAuth token unavailable — run /login to restore Remote Control\n"
    back = "  /remote-control is active · Continue here, on your phone, or at\n"
    assert projects._dropped("work done\n" + lost + "❯ \n")
    assert not projects._dropped(lost + "resumed\n" + back)  # old history, connected again
    assert not projects._dropped(back)
    assert not projects._dropped("● Remote Control disconnected (code 4090)\n")  # ended in the app
    assert projects.ended_in_app("● Remote Control disconnected (code 4090)\n") == "archived"


def test_unconnected_needs_no_bridge_and_time():
    now = time.time() * 1000
    old = now - (projects.BRIDGE_WITHIN + 5) * 1000
    assert projects._unconnected({"bridgeSessionId": None, "startedAt": old})
    assert projects._unconnected({"startedAt": old})
    assert not projects._unconnected({"bridgeSessionId": None, "startedAt": now})
    assert not projects._unconnected({"bridgeSessionId": "session_1", "startedAt": old})
    assert not projects._unconnected({"bridgeSessionId": None})


SID = "5f3c2467-1941-5f07-8283-9ba3d5c2bd84"


def _session_file(home, pid, tmux, **fields):
    d = home / ".claude/sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{pid}.json").write_text(json.dumps({
        "pid": pid, "sessionId": SID, "cwd": str(home / "Projects/A"), "tmux": tmux, **fields}))


def test_unconnected_sessions_only_of_remote_control(tmp_path, monkeypatch):
    monkeypatch.setattr(projects.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path / "Projects"))
    (tmp_path / "Projects/A").mkdir(parents=True)
    me = os.getpid()
    _session_file(tmp_path, me, "rs-A:0", name="post", startedAt=1000)
    assert projects.unconnected_sessions() == ["A: post"]
    _session_file(tmp_path, me, "rs-A:0", name="post", startedAt=1000, bridgeSessionId="session_1")
    assert projects.unconnected_sessions() == []
    # a terminal over ssh never has a bridge and is none of our business
    _session_file(tmp_path, me, "", name="ssh", startedAt=1000)
    assert projects.unconnected_sessions() == []


def test_unconnected_is_shown():
    remote = projects.Remote(enabled=True, unconnected=["post"])
    p = SimpleNamespace(name="A", remote=remote, history=0, last_session=None)
    assert "1 not connected" in overview.sessions_cell(p)
    assert "A: post" in overview.health_notice([p], False)
    assert overview.health_notice([SimpleNamespace(name="B", remote=projects.Remote())], False) == ""


def test_a_project_with_a_dot(tmp_path, monkeypatch):
    """tmux turns "." into "_" in a session's name and reads it as a pane in a target: Claude
    was not found, and killed instead of stopped (26 December 2026)."""
    monkeypatch.setattr(projects.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path / "Projects"))
    (tmp_path / "Projects/my.app").mkdir(parents=True)
    asked = []
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: (asked.append(cmd), "")[1])
    _session_file(tmp_path, os.getpid(), "rs-my_app:@0.%0", cwd=str(tmp_path / "Projects/my.app"))
    assert [s.id for s in projects.sessions("my.app")] == [SID]
    root = Path(projects.__file__).parent.parent
    files = [root / "bin/hutkeeper-resume", root / "systemd/hutkeeper-rc@.service"]
    assert not any("-t rc-" in f.read_text() or '-t "rs-' in f.read_text() for f in files)
    assert not any("-t" in cmd for cmd in asked if cmd[0] == "tmux")
