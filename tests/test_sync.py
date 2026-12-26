"""Active, Archive, Trash: what the app did with a session, mirrored on this machine
(projects.sync_sessions)."""
import json
import os

import pytest

from hutkeeper import cloud, projects
from hutkeeper.pages import overview

READY = """·✔︎· Ready · A · main
    Capacity: 0/32 · New sessions will be created in the current directory
Code anywhere with the Claude mobile app or https://claude.ai/code?environment=e
"""
RECONNECTING = "·|· Reconnecting · retrying in 30s · disconnected 9m 50s\n"
S1 = "11111111-1111-1111-1111-111111111111"
S2 = "22222222-2222-2222-2222-222222222222"
APP = {S1: "session_01AAAAAAAAAAAAAAAAAAAAAAAA", S2: "session_01BBBBBBBBBBBBBBBBBBBBBBBB"}
ARCHIVED_HERE = "● Remote Control disconnected — this session was ended or archived from another device or app (code 4090)\n"
DELETED_HERE = ("● Remote Control disconnected — the server no longer reports this session — it may\n"
                "have been deleted from another device or app (code 4090)\n")


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A fake the machine: ~/Projects/A with Remote Control, sessions as files in
    ~/.claude/sessions, the app as `app` and `titles` say (cloud.look). Returns a namespace."""
    home = tmp_path / "home"
    (home / "Projects/A").mkdir(parents=True)
    (home / ".claude/sessions").mkdir(parents=True)
    (home / ".claude.json").write_text(json.dumps({"projects": {
        str(home / "Projects/A"): {"hasTrustDialogAccepted": True}}}))
    monkeypatch.setattr(projects.Path, "home", lambda: home)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(home / "Projects"))

    class R:
        enabled, pane, rs_panes, app, asked, calls = True, READY, {}, {}, [], []
        titles: dict = {}
        clock = [1_000_000.0]

    r = R()
    monkeypatch.setattr(projects.time, "time", lambda: r.clock[0])

    def run(cmd, cwd=None, timeout=10):
        if cmd[:3] == ["systemctl", "--user", "is-enabled"]:
            return "enabled\n" if r.enabled else "disabled\n"
        if cmd[:3] == ["systemctl", "--user", "is-active"]:
            return "active\n"
        if cmd[0] == "tmux":
            return r.pane if cmd[2].startswith("rc-") else r.rs_panes.get(cmd[2][3:], "")
        return ""

    def act(cmd, cwd=None, timeout=120):
        r.calls.append(cmd)
        if cmd[:3] == ["systemctl", "--user", "stop"] and "hutkeeper-resume@A:" in cmd[-1]:
            r.session(cmd[-1].split(":")[1], alive=False)  # Ctrl-C, ended at once
        return True, ""

    def look(ids):
        r.asked.append(list(ids))
        return {i: (r.app.get(i, ""), r.titles.get(i, "")) for i in ids if i in r.app or i in r.titles}

    monkeypatch.setattr(projects, "run", run)
    monkeypatch.setattr(projects, "act", act)
    monkeypatch.setattr(cloud, "look", look)

    def session(sid, alive=True, resumed=False, app=True):
        f = home / f".claude/sessions/{sid[:4]}.json"
        if not alive:
            f.unlink(missing_ok=True)
            return
        f.write_text(json.dumps({"pid": os.getpid(), "sessionId": sid, "cwd": str(home / "Projects/A"),
                                 "tmux": "rs-A:@0.%0" if resumed else "rc-A:@0.%0", "status": "idle",
                                 "bridgeSessionId": APP[sid] if app else None}))
        t = projects._transcript("A", sid)
        if not t.exists():
            t.parent.mkdir(parents=True, exist_ok=True)
            t.write_text(json.dumps({"type": "session-owner", "accountUuid": "acct", "organizationUuid": "org"})
                         + "\n" + json.dumps({"type": "user", "message": {"content": "hello"}}) + "\n")

    def stop(instance, after=30):
        """hutkeeper-stopped, `after` seconds after the last round."""
        f = projects.stopped_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a") as fh:
            fh.write(f"{instance} {r.clock[0] + after:.0f}\n")
        r.clock[0] += 60

    r.session, r.stop, r.home = session, stop, home
    return r


def started(r):
    return [c[3] for c in r.calls if c[:3] == ["systemctl", "--user", "start"]]


def state(sid):
    return projects.session_states("A").get(sid, "")


def pointers(sid):
    return [json.loads(line)["bridgeSessionId"] for line in projects._transcript("A", sid).open()
            if '"bridge-session"' in line]


def test_a_running_session_is_active_with_its_app_id(host):
    host.session(S1)
    assert projects.sync_sessions() == []
    assert state(S1) == "active" and projects._ledger()["A"][S1]["app"] == APP[S1]
    assert host.asked == [[APP[S1]]]  # only its title: nothing to decide


def test_a_running_session_is_named_as_in_the_app(host):
    host.session(S1)
    projects.sync_sessions()
    host.clock[0] += 60
    host.titles[APP[S1]] = "Just say hello"  # the app names it after the first prompt
    projects.sync_sessions()
    assert [s.name for s in projects.sessions("A")] == ["Just say hello"]
    assert projects.session_titles("A") == {S1: "Just say hello"}
    host.clock[0] += 60
    projects.sync_sessions()
    assert len(host.asked) == 2  # with a title, asked again only after TITLE_EVERY
    host.clock[0] += projects.TITLE_EVERY
    host.titles[APP[S1]] = "Renamed"
    projects.sync_sessions()
    assert len(host.asked) == 3 and projects.sessions("A")[0].name == "Renamed"


def test_archived_in_the_app_goes_to_the_archive(host):
    host.session(S1)
    projects.sync_sessions()
    host.session(S1, alive=False)  # the app archived it, the server ended it
    host.app = {APP[S1]: "archived"}
    assert projects.sync_sessions() == [f"A: session {S1[:8]} archived in the app - in the archive"]
    assert state(S1) == "archived" and started(host) == []
    assert projects.sync_sessions() == [] and started(host) == []


def test_deleted_in_the_app_goes_to_the_trash(host):
    from hutkeeper import transcripts
    host.session(S1)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.app = {APP[S1]: "gone"}
    assert projects.sync_sessions() == [f"A: session {S1[:8]} deleted in the app - in the trash"]
    assert [t.id for t in transcripts.in_trash("A")] == [S1] and state(S1) == ""


def test_archived_by_our_own_stop_comes_back_in_the_same_app_session(host):
    host.session(S1)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.stop("A")  # a reboot: hutkeeper-rc@A stopped cleanly and archived it in the app
    host.app = {APP[S1]: "archived"}
    assert projects.sync_sessions() == [f"A: session {S1[:8]} resumed"]
    assert started(host) == [f"hutkeeper-resume@A:{S1}"]
    assert pointers(S1) == ["cse_" + APP[S1].split("_", 1)[1]]  # joins its app session, no twin
    host.session(S1, resumed=True)
    projects.sync_sessions()
    assert state(S1) == "active" and "machine_ended" not in projects._ledger()["A"][S1]
    assert pointers(S1) == ["cse_" + APP[S1].split("_", 1)[1]]  # written once


def test_a_stop_while_offline_archived_nothing(host):
    """Remote Control gave up without network: what is archived in the app was you."""
    host.session(S1)
    host.pane = RECONNECTING
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.stop("A")
    host.app = {APP[S1]: "archived"}
    projects.sync_sessions()
    assert state(S1) == "archived" and started(host) == []


def test_still_active_in_the_app_comes_back_and_unknown_waits(host):
    host.session(S1)
    host.session(S2)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.session(S2, alive=False)
    host.app = {APP[S1]: "active"}  # S2: the service said nothing clear
    assert projects.sync_sessions() == [f"A: session {S1[:8]} resumed"]
    assert state(S2) == "active" and started(host) == [f"hutkeeper-resume@A:{S1}"]


def test_switched_off_goes_to_the_archive_and_stays(host):
    host.session(S1)
    projects.sync_sessions()
    projects.remote_action("A", "off")
    host.session(S1, alive=False)
    host.enabled = False
    host.stop("A")
    host.app = {APP[S1]: "archived"}
    projects.sync_sessions()
    assert state(S1) == "archived" and started(host) == []


def test_a_resumed_session_archived_or_deleted_in_the_app_ends_here(host):
    from hutkeeper import transcripts
    host.session(S1, resumed=True)
    host.session(S2, resumed=True)
    host.rs_panes = {S1: "work\n" + ARCHIVED_HERE, S2: DELETED_HERE}
    # (the fake stop ends it at once; in truth the trash waits for the next round, as
    # transcripts.delete leaves a running session alone)
    assert projects.sync_sessions() == [f"A: session {S1[:8]} archived in the app - ended here too",
                                        f"A: session {S2[:8]} deleted in the app - ended here too",
                                        f"A: session {S2[:8]} deleted in the app - in the trash"]
    assert [c for c in host.calls if c[2] == "stop"] == [
        ["systemctl", "--user", "stop", "--no-block", f"hutkeeper-resume@A:{s}"] for s in (S1, S2)]
    host.stop(f"A:{S1}")  # our own stop must not count as the machine archiving it
    host.app = {APP[S1]: "archived"}
    assert projects.sync_sessions() == []
    assert state(S1) == "archived" and started(host) == []
    assert [t.id for t in transcripts.in_trash("A")] == [S2]


def test_restart_from_here_resumes_into_the_same_app_session(host, monkeypatch):
    host.session(S1)
    projects.sync_sessions()
    act = projects.act

    def restart(cmd, cwd=None, timeout=120):
        if cmd[:3] == ["systemctl", "--user", "restart"]:
            host.session(S1, alive=False)
        return act(cmd, cwd, timeout)

    monkeypatch.setattr(projects, "act", restart)
    assert projects.remote_action("A", "restart") == (True, "1 session(s) resumed.")
    assert started(host) == [f"hutkeeper-resume@A:{S1}"] and len(pointers(S1)) == 1


def test_a_resume_that_does_not_take_goes_to_the_archive(host):
    host.session(S1)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.app = {APP[S1]: "active"}
    for _ in range(projects.TRIES):
        projects.sync_sessions()
        projects.sync_sessions()  # too soon: not again
        host.clock[0] += projects.RETRY_AFTER
    assert started(host) == [f"hutkeeper-resume@A:{S1}"] * projects.TRIES
    assert projects.sync_sessions() == [f"A: session {S1[:8]} did not come back after 3 tries - in the archive"]
    assert state(S1) == "archived"


def test_archived_ones_are_checked_now_and_then(host):
    from hutkeeper import transcripts
    host.session(S1)
    host.session(S2)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.session(S2, alive=False)
    host.app = {APP[S1]: "archived", APP[S2]: "archived"}
    projects.sync_sessions()
    assert state(S1) == state(S2) == "archived"
    host.app = {APP[S1]: "gone", APP[S2]: "active"}  # deleted / taken out of the archive in the app
    host.clock[0] += projects.CHECK_ARCHIVE_EVERY
    log = projects.sync_sessions()
    assert f"A: session {S1[:8]} deleted in the app - in the trash" in log
    assert f"A: session {S2[:8]} resumed" in log and state(S2) == "active"
    assert [t.id for t in transcripts.in_trash("A")] == [S1]


def test_activate_from_the_archive(host):
    host.session(S1)
    projects.sync_sessions()
    host.session(S1, alive=False)
    host.app = {APP[S1]: "archived"}
    projects.sync_sessions()
    assert projects.activate("A", S1) == (True, f"Session {S1[:8]} is active again - also in the app.")
    assert started(host) == [f"hutkeeper-resume@A:{S1}"] and state(S1) == "active" and len(pointers(S1)) == 1
    host.session(S1, resumed=True)
    assert projects.activate("A", S1) == (False, "It is running already.")
    assert projects.activate("A", "../x")[0] is False and projects.activate("B", S1)[0] is False


def test_sessions_from_before_count_as_archived(host):
    host.session(S1)
    host.session(S1, alive=False)  # its transcript stays; Hutkeeper never saw it run
    assert projects.sync_sessions() == [] and state(S1) == "" and started(host) == []


def test_point_needs_an_owner_and_a_known_id(host):
    host.session(S1)
    host.session(S1, alive=False)
    assert not projects.point("A", S1, "bogus") and pointers(S1) == []
    assert projects.point("A", S1, "cse_01AAAAAAAAAAAAAAAAAAAAAAAA")
    assert projects.point("A", S1, APP[S1]) and len(pointers(S1)) == 1


def test_ended_in_app_reads_the_last_disconnect():
    assert projects.ended_in_app("x\n" + ARCHIVED_HERE) == "archived"
    assert projects.ended_in_app(DELETED_HERE) == "deleted"  # wrapped over two lines
    assert projects.ended_in_app("● Remote Control disconnected — transport closed permanently (code 404)\n") == "deleted"
    assert projects.ended_in_app(ARCHIVED_HERE + "  /remote-control is active · Continue here\n") == ""
    assert projects.ended_in_app("● Remote Control disconnected — OAuth token unavailable\n") == ""


def test_cloud_state_words():
    assert cloud.state({"status": "ok", "session": {"status": "archived"}}) == "archived"
    assert cloud.state({"status": "ok", "session": {"status": "idle", "lifecycle_status": "active"}}) == "active"
    assert cloud.state({"status": "unavailable", "reason": "not_found"}) == "gone"
    assert cloud.state({"status": "unavailable", "reason": "temporarily_unavailable"}) == ""
    assert cloud.state({}) == "" and cloud.state({"status": "ok", "session": {"status": "new"}}) == ""
    assert cloud.title({"status": "ok", "session": {"title": " Just say\n hello "}}) == "Just say hello"
    assert cloud.title({"status": "unavailable"}) == "" and cloud.title({"session": {"title": 3}}) == ""


def test_says_so_when_the_app_gives_no_clear_answer_for_a_while(monkeypatch):
    clock, answers = [1000.0], [[{}]]
    monkeypatch.setattr(cloud, "_deaf_since", 0.0)
    monkeypatch.setattr(cloud, "ask", lambda requests: answers[0])
    monkeypatch.setattr(cloud.time, "time", lambda: clock[0])
    monkeypatch.setattr(projects, "disconnected_servers", lambda: [])
    cloud.look(["session_a"])
    assert not cloud.deaf()  # one silent round is nothing
    clock[0] += cloud.DEAF_AFTER + 1
    answers[0] = None
    cloud.look(["session_a"])
    assert cloud.deaf() and "app-silent" in projects.problems()
    assert "No word from the app" in overview.health_notice([], False)
    answers[0] = [{"status": "ok", "session": {"status": "idle"}}]
    cloud.look(["session_a"])
    assert not cloud.deaf() and "app-silent" not in projects.problems()
