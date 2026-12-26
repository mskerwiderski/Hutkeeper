import json
import os

import pytest
from starlette.testclient import TestClient

from hutkeeper import projects, transcripts, web
from hutkeeper.pages import overview

HOST = "https://hut.example.ts.net"
OWNER = {"Tailscale-User-Login": "owner@example.com", "Origin": HOST}
OLD = "76062594-a73c-5ade-96e1-260f00f1e51f"
LIVE = "c59b4ba6-88e0-51d5-beab-4aa10bc7fdf8"
GONE = "885cf885-3ba8-5176-b102-1699c3cbad14"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """~/Projects/A with three stored sessions (LIVE running) and its memory."""
    home = tmp_path / "home"
    (home / "Projects/A").mkdir(parents=True)
    monkeypatch.setattr(projects.Path, "home", lambda: home)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(home / "Projects"))
    monkeypatch.setenv("HUTKEEPER_USERS", str(tmp_path / "users.json"))
    d = projects.transcript_dir(home / "Projects/A")
    (d / "memory").mkdir(parents=True)
    (d / "memory/MEMORY.md").write_text("- Kiwi")
    lines = {
        OLD: [{"type": "user", "isMeta": True, "message": {"content": "Caveat: local commands"}},
              {"type": "user", "message": {"content": "<command-name>/clear</command-name>"}},
              {"type": "user", "message": {"content": "Mein   Codewort\nist Kiwi"}},
              {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}}],
        LIVE: [{"type": "user", "message": {"content": "Hi"}},
               {"type": "custom-title", "customTitle": "Test Session"}],
        GONE: [{"type": "user", "message": {"content": "Und Banane?"}}],
    }
    for sid, records in lines.items():
        (d / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    (d / OLD / "tool-results").mkdir(parents=True)
    (d / OLD / "tool-results/x.txt").write_text("y" * 100)
    os.utime(d / f"{GONE}.jsonl", (1, 1))
    os.utime(d / f"{LIVE}.jsonl", (2, 2))
    s = home / ".claude/sessions"
    s.mkdir(parents=True)
    (s / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": LIVE, "cwd": "/elsewhere"}))
    return home, d


def test_stored_sessions_titles_and_running(env):
    _, d = env
    ss = transcripts.stored("A")
    assert [(s.id, s.title, s.running) for s in ss] == [
        (OLD, "Mein Codewort ist Kiwi", False), (LIVE, "Test Session", True),
        (GONE, "Und Banane?", False)]
    assert ss[0].size == (d / f"{OLD}.jsonl").stat().st_size + 100
    assert projects.history(projects.root() / "A")[0] == 3


def test_delete_moves_to_trash_never_a_running_one(env):
    home, d = env
    ok, msg = transcripts.delete("A", [OLD, LIVE, "../memory", "memory", OLD])
    assert ok and "1 session(s)" in msg
    assert not (d / f"{OLD}.jsonl").exists() and not (d / OLD).exists()
    assert (d / f"{LIVE}.jsonl").exists() and (d / "memory/MEMORY.md").exists()
    assert transcripts.trash("A")[0] == 1
    assert list(transcripts.trash_dir("A").glob(f"*/{OLD}/tool-results/x.txt"))
    assert not transcripts.delete("A", [LIVE])[0]
    assert not transcripts.delete("..", [GONE])[0]
    assert transcripts.delete("A", [GONE])[0]  # same second: a trash folder of its own
    assert transcripts.trash("A")[0] == 2
    assert transcripts.empty_trash("A")[0] and transcripts.trash("A") == (0, 0)
    assert (d / "memory/MEMORY.md").exists()


def test_page_and_actions_need_an_operator_from_our_page(env, tmp_path):
    _, d = env
    client = TestClient(web.app, base_url=HOST)
    r = client.get("/project/A/sessions", headers=OWNER)
    assert r.status_code == 200 and "Mein Codewort ist Kiwi" in r.text
    assert f'value="{OLD}"' in r.text and f'value="{LIVE}"' not in r.text and "running" in r.text
    (tmp_path / "users.json").write_text(json.dumps({"users": {"v@example.com": "view"}}))
    viewer = {"Tailscale-User-Login": "v@example.com", "Origin": HOST}
    assert client.get("/project/A/sessions", headers=viewer).status_code == 403
    assert client.post("/project/A/sessions/delete", data={"id": OLD}, headers=viewer).status_code == 403
    r = client.post("/project/A/sessions/delete", data={"id": OLD},
                    headers={**OWNER, "Origin": "https://evil.example"})
    assert r.status_code == 403 and (d / f"{OLD}.jsonl").exists()
    r = client.post("/project/A/sessions/delete", data={"id": OLD}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and not (d / f"{OLD}.jsonl").exists()
    assert "Empty trash (1" in client.get("/project/A/sessions", headers=OWNER).text


def test_delete_all_sessions_of_picked_projects(env, tmp_path):
    home, d = env
    (home / "Projects/B").mkdir()
    b = projects.transcript_dir(home / "Projects/B")
    b.mkdir(parents=True)
    (b / f"{GONE}.jsonl").write_text('{"type": "user", "message": {"content": "B"}}\n')
    assert transcripts.delete_all(["../A", "Nope"]) == (False, "No sessions to delete.")
    client = TestClient(web.app, base_url=HOST)
    (tmp_path / "users.json").write_text(json.dumps({"users": {"v@example.com": "view"}}))
    viewer = {"Tailscale-User-Login": "v@example.com", "Origin": HOST}
    r = client.post("/sessions/delete", data={"project": ["A"]}, headers=viewer)
    assert r.status_code == 403 and (d / f"{OLD}.jsonl").exists()
    r = client.post("/sessions/delete", data={"project": ["A"]},
                    headers={**OWNER, "Origin": "https://evil.example"})
    assert r.status_code == 403 and (d / f"{OLD}.jsonl").exists()
    r = client.post("/sessions/delete", data={"project": ["A", "B", "A"]}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?msg=")
    assert [s.id for s in transcripts.stored("A")] == [LIVE]  # the running one stays
    assert transcripts.stored("B") == [] and (d / "memory/MEMORY.md").exists()
    assert transcripts.trash("A")[0] == 2 and transcripts.trash("B")[0] == 1
    assert transcripts.delete_all(["A"]) == (False, "No sessions to delete - 1 running session(s) stay.")


def test_overview_offers_a_pick_only_to_operators_with_sessions(env):
    p = projects.Project.__new__(projects.Project)
    p.name, p.history = "A", 3
    assert 'class="pick" value="A"' in overview.project_title(p, True)
    assert "pick" not in overview.project_title(p, False)
    p.history = 0
    assert "pick" not in overview.project_title(p, True)


def test_resumed_session_archived_in_the_app_is_ended(env, monkeypatch):
    home, _ = env
    (home / ".claude/sessions/2.json").write_text(json.dumps({
        "pid": os.getpid(), "sessionId": GONE, "cwd": str(home / "Projects/A"),
        "tmux": "rs-A:@0.%0", "name": "hutkeeper-3e"}))
    screens = {f"rs-{GONE}": "● Remote Control disconnected — this session was ended or archived "
                             "from another device or app (code 4090)\n"}
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: screens.get(cmd[2], "") if cmd[0] == "tmux" else "")
    calls = []
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (calls.append(cmd), (True, ""))[1])
    r = projects.remote_state("A")
    assert r.resumed == [] and calls == []  # the page only leaves it out; sync_sessions ends it
    projects.sync_sessions()
    assert calls == [["systemctl", "--user", "stop", "--no-block", f"hutkeeper-resume@A:{GONE}"]]
    assert projects.session_states("A") == {GONE: "archived"}
    screens[f"rs-{GONE}"] = "● Remote Control disconnected - reconnecting\n"  # may come back: stays
    assert projects.remote_state("A").resumed == ["hutkeeper-3e"]


def test_deleted_sessions_on_the_projects_trash_page(env):
    _, d = env
    client = TestClient(web.app, base_url=HOST)
    assert "Deleted sessions" not in client.get("/trash", headers=OWNER).text
    transcripts.delete("A", [OLD, GONE])
    assert transcripts.trashed() == [("A", 2, transcripts.trash("A")[1])]
    text = client.get("/trash", headers=OWNER).text
    assert "Deleted sessions" in text and 'href="/project/A/sessions"' in text
    assert "No project folders in the trash" in text
    r = client.post("/project/A/sessions/empty", data={"from": "trash"}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/trash?")
    assert transcripts.trashed() == [] and (d / "memory/MEMORY.md").exists()


def test_empty_trash_takes_folders_and_all_deleted_sessions(env):
    home, d = env
    client = TestClient(web.app, base_url=HOST)
    assert "Empty trash</button>" not in client.get("/trash", headers=OWNER).text
    transcripts.delete("A", [OLD])
    gone = transcripts.trash_root() / "-home-user-Projects-Gone/20260101-000000"
    gone.mkdir(parents=True)  # sessions of a project that is no longer there
    (gone / f"{GONE}.jsonl").write_text("{}\n")
    (home / "Projects/.trash/B-20260101-000000").mkdir(parents=True)
    text = client.get("/trash", headers=OWNER).text
    assert "Delete 1 project folder(s) and 2 session(s) for good?" in text
    assert "Projects no longer there" in text
    page = client.get("/", headers=OWNER).text  # what Empty trash removes
    assert 'title="1 project folder(s), 2 deleted session(s)">Trash (3)' in page
    r = client.post("/trash/empty", headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and "2%20session" in r.headers["location"]
    assert list(transcripts.trash_root().iterdir()) == []
    assert not (home / "Projects/.trash/B-20260101-000000").exists()
    assert (d / "memory/MEMORY.md").exists() and (d / f"{LIVE}.jsonl").exists()


def test_trash_lists_and_restores(env):
    _, d = env
    transcripts.delete("A", [OLD])
    [t] = transcripts.in_trash("A")
    assert (t.id, t.title) == (OLD, "Mein Codewort ist Kiwi")
    assert not transcripts.restore("A", "../" + t.stamp, OLD)[0]
    assert not transcripts.restore("A", t.stamp, GONE)[0]
    (d / f"{OLD}.jsonl").write_text("")  # one is back already: stays in the trash
    assert not transcripts.restore("A", t.stamp, OLD)[0]
    (d / f"{OLD}.jsonl").unlink()
    ok, msg = transcripts.restore("A", t.stamp, OLD)
    assert ok and (d / f"{OLD}.jsonl").exists() and (d / OLD / "tool-results/x.txt").exists()
    assert transcripts.in_trash("A") == [] and not (transcripts.trash_dir("A") / t.stamp).exists()


def test_messages_text_only_claude_merged(tmp_path):
    f = tmp_path / "s.jsonl"
    records = [
        {"type": "user", "isMeta": True, "message": {"content": "Caveat"}},
        {"type": "user", "message": {"content": "Wie spät?"}, "timestamp": "2026-10-17T08:29:11.021Z"},
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": "hm"},
                                                      {"type": "text", "text": "Ich schaue nach."}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "10:29"}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "10:29 Uhr."}]}},
        {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "x"}]}},
    ]
    f.write_text("".join(json.dumps(r) + "\n" for r in records) + "not json\n")
    ms = transcripts.messages(f)
    assert [(m.role, m.text) for m in ms] == [("you", "Wie spät?"),
                                              ("claude", "Ich schaue nach.\n\n10:29 Uhr.")]
    assert ms[0].when.hour == 8


def test_session_page_shows_what_was_said(env):
    _, d = env
    client = TestClient(web.app, base_url=HOST)
    r = client.get(f"/project/A/sessions/{OLD}", headers=OWNER)
    assert r.status_code == 200 and "Mein   Codewort\nist Kiwi" in r.text and "Restore" not in r.text
    transcripts.delete("A", [OLD])
    [t] = transcripts.in_trash("A")
    page = client.get("/project/A/sessions", headers=OWNER).text
    assert f"/project/A/sessions/{OLD}?trash={t.stamp}" in page and "Empty trash (1" in page
    r = client.get(f"/project/A/sessions/{OLD}?trash={t.stamp}", headers=OWNER)
    assert "in the trash" in r.text and 'action="/project/A/sessions/restore"' in r.text
    for url in (f"/project/A/sessions/{OLD}", f"/project/A/sessions/{OLD}?trash=..",
                "/project/A/sessions/memory", "/project/../sessions/x"):
        r = client.get(url, headers=OWNER, follow_redirects=False)
        assert r.status_code in (303, 404) and "Mein" not in r.text, url
    r = client.post("/project/A/sessions/restore", data={"stamp": t.stamp, "id": OLD}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and (d / f"{OLD}.jsonl").exists()
