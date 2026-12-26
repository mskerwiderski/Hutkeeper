import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from conftest import as_, person
from hutkeeper import manage, plugins, projects, web
from hutkeeper.pages import overview

OWNER = {**as_("owner@example.com")}
HOST = "hut.example.ts.net"


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A fake ~ with ~/Projects/A (trusted) and ~/Projects/B (not trusted)."""
    home = tmp_path / "home"
    (home / "Projects/A").mkdir(parents=True)
    (home / "Projects/B").mkdir(parents=True)
    (home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "projects": {
        str(home / "Projects/A"): {"hasTrustDialogAccepted": True},
        str(home / "Projects/B"): {"hasTrustDialogAccepted": False}}}))
    monkeypatch.setattr(projects.Path, "home", lambda: home)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(home / "Projects"))
    person("owner@example.com", "owner", outside=True)
    calls = []
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (calls.append(cmd), (True, ""))[1])
    return home, calls


def test_remote_action_runs_systemctl(env):
    _, calls = env
    assert projects.remote_action("A", "restart") == (True, "")
    assert calls == [["systemctl", "--user", "restart", "hutkeeper-rc@A.service"]]


def test_remote_action_refuses_untrusted_bad_names_unknown_actions(env):
    _, calls = env
    ok, msg = projects.remote_action("B", "on")
    assert not ok and "trusted" in msg
    assert projects.remote_action("B", "off")[0]  # stopping needs no trust
    for name in ("../A", "C", ".claude", ""):
        assert not projects.remote_action(name, "on")[0]
    assert not projects.remote_action("A", "kill")[0]
    assert calls == [["systemctl", "--user", "disable", "--now", "hutkeeper-rc@B.service"],
                     ["systemctl", "--user", "stop", "hutkeeper-resume@B:*"]]


@pytest.fixture
def client(env):
    return TestClient(web.app, base_url=f"https://{HOST}")


def test_post_from_own_page(client, env):
    _, calls = env
    r = client.post("/project/A/rc", data={"action": "restart"}, follow_redirects=False,
                    headers={**OWNER, "Origin": f"https://{HOST}"})
    assert r.status_code == 303 and "restarted" in r.headers["location"]
    assert calls == [["systemctl", "--user", "restart", "hutkeeper-rc@A.service"]]


def test_post_from_other_site_is_refused(client, env):
    _, calls = env
    for extra in ({"Origin": "https://evil.example"}, {}, {"Sec-Fetch-Site": "cross-site"}):
        r = client.post("/project/A/rc", data={"action": "off"}, headers={**OWNER, **extra})
        assert r.status_code == 403
    assert calls == []


def test_viewer_may_not_act(client, env, tmp_path):
    person("v@example.com", "view")
    r = client.post("/project/A/rc", data={"action": "off"},
                    headers={**as_("v@example.com"), "Origin": f"https://{HOST}"})
    assert r.status_code == 403 and "only look" in r.text
    assert env[1] == []


def test_version_compare_and_restart_need():
    p = plugins.Plugin("x@m", "x", "m", "0.5.4", "0.5.10", True, None)
    assert p.outdated
    assert not plugins.Plugin("x@m", "x", "m", "1.0.0", "1.0.0", True, None).outdated
    assert not plugins.Plugin("x@m", "x", "m", "1.0.0", "", True, None).outdated
    r = projects.Remote(active=True, started=100)
    assert plugins.needs_restart(r, 200) and not plugins.needs_restart(r, 50)
    assert not plugins.needs_restart(projects.Remote(active=False, started=100), 200)


def test_latest_versions_from_marketplace_copies(env):
    home, _ = env
    d = home / ".claude/plugins/marketplaces/my-toolkit/.claude-plugin"
    d.mkdir(parents=True)
    (d / "marketplace.json").write_text(json.dumps(
        {"plugins": [{"name": "my-plugin", "version": "0.5.6"}, {"name": "broken"}]}))
    assert plugins.latest_versions() == {"my-plugin@my-toolkit": "0.5.6"}


def test_plugin_descriptions(client, env, monkeypatch):
    home, _ = env
    person("v@example.com", "view")
    d = home / "cache/my-plugin/.claude-plugin"
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps({"description": "Checks <b>every</b>\n commit"}))
    broken = home / "cache/broken/.claude-plugin"
    broken.mkdir(parents=True)
    (broken / "plugin.json").write_text("[]")
    monkeypatch.setattr(projects, "run", lambda *a, **k: json.dumps([
        {"id": "a@builtin", "summary": "Built in"},
        {"id": "b@m", "installPath": str(d.parent)},
        {"id": "c@m", "installPath": str(broken.parent)},
        {"id": "d@m", "installPath": str(home / "gone")}]))
    assert [p.description for p in plugins.installed()] == ["Built in", "Checks <b>every</b> commit", "", ""]
    text = client.get("/plugins", headers=as_("v@example.com")).text
    assert "Checks &lt;b&gt;every&lt;/b&gt; commit" in text and text.count('about">') == 2


def test_built_in_plugins_have_no_version(client, monkeypatch):
    person("v@example.com", "view")
    monkeypatch.setattr(projects, "run", lambda *a, **k: json.dumps([{"id": "a@builtin", "version": "unknown"}]))
    text = client.get("/plugins", headers=as_("v@example.com")).text
    assert ">built in</span>" in text and "unknown" not in text


def test_projects_and_plugins_fold(client, monkeypatch):
    """The arrows and the switch show only once the script has found them."""
    monkeypatch.setattr(projects, "run", lambda *a, **k: json.dumps([{"id": "a@m", "version": "1"}]))
    person("v@example.com", "view")
    for url, group in (("/", "projects"), ("/plugins", "plugins")):
        text = client.get(url, headers=as_("v@example.com")).text
        assert f'data-fold="{group}"' in text and "RC.fold()" in text
        assert text.count("data-fold-all") == 1 and '<label class="foldall" hidden>' in text
        assert text.count('class="icon fold"') == text.count("data-fold-head") == text.count("data-name=") > 0


def test_last_plugin_change():
    t = datetime(2026, 10, 8, tzinfo=timezone.utc)
    ps = [plugins.Plugin("a@m", "a", "m", "1", "1", True, t),
          plugins.Plugin("b@m", "b", "m", "1", "1", True, None)]
    assert plugins.last_plugin_change(ps) == t.timestamp()
    assert plugins.last_plugin_change([]) == 0


def test_trust_page_offers_the_terminal(client):
    r = client.get("/project/B/trust", headers=OWNER)
    assert r.status_code == 200 and "Open terminal" in r.text
    assert client.get("/project/..%2FA/trust", headers=OWNER,
                      follow_redirects=False).status_code in (303, 404)


def test_setup_keys_are_a_fixed_set(env, monkeypatch):
    _, calls = env
    monkeypatch.setattr(manage, "setup_running", lambda name: True)
    assert manage.setup_key("B", "y")[0]
    assert calls[-1] == ["tmux", "-L", "setup-B", "send-keys", "-t", "setup", "y", "Enter"]
    assert manage.setup_key("B", "down")[0]
    assert calls[-1] == ["tmux", "-L", "setup-B", "send-keys", "-t", "setup", "Down"]
    for bad in ("C-c", "yes", "y; rm", "", "Escape"):
        assert not manage.setup_key("B", bad)[0]
    assert not manage.setup_key("../B", "y")[0]


def test_trust_key_needs_own_page_and_operator(client, env, tmp_path):
    _, calls = env
    r = client.post("/project/B/trust/key", data={"key": "y"},
                    headers={**OWNER, "Origin": "https://evil.example"})
    assert r.status_code == 403 and calls == []
    person("v@example.com", "view")
    viewer = {**as_("v@example.com")}
    assert client.get("/project/B/trust/screen", headers=viewer).status_code == 403


def test_finish_refuses_untrusted(env, monkeypatch):
    monkeypatch.setattr(manage, "setup_running", lambda name: False)
    ok, msg = manage.setup_finish("B")
    assert not ok and "not trusted" in msg


def test_finish_waits_for_the_spawn_mode(env, monkeypatch):
    """A is trusted but has no spawn mode yet: systemd's server would wait for that
    question forever, so Finish keeps the terminal open and starts nothing."""
    _, calls = env
    monkeypatch.setattr(manage, "setup_running", lambda name: True)
    ok, msg = manage.setup_finish("A")
    assert not ok and "spawn mode" in msg and calls == []


def _session(home, key, pid, sid, pane, name="A", status="idle", cwd=None):
    d = home / ".claude/sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{key}.json").write_text(json.dumps({
        "pid": pid, "sessionId": sid, "cwd": cwd or str(home / f"Projects/{name}"),
        "tmux": pane, "name": key, "status": status}))


SID1 = "76062594-a73c-5ade-96e1-260f00f1e51f"
SID2 = "c59b4ba6-88e0-51d5-beab-4aa10bc7fdf8"


def test_sessions_of_a_project(env):
    home, _ = env
    me = os.getpid()
    _session(home, "a", me, SID1, "rc-A:@0.%0")
    _session(home, "b", me, SID2, "rs-A:@0.%0", status="busy")
    _session(home, "c", me, "not-an-id", "rc-A:@0.%0")
    _session(home, "d", me, SID2, "")                    # a terminal over ssh
    _session(home, "e", 999999, SID2, "rc-A:@0.%0")      # dead
    _session(home, "f", me, SID2, "rc-AB:@0.%0")         # another project's server
    _session(home, "g", me, SID2, "rc-B:@0.%0", name="B")
    ss = projects.sessions("A")
    assert [(s.id, s.resumed, s.status) for s in ss] == [(SID1, False, "idle"), (SID2, True, "busy")]


def _systemd(monkeypatch, pane, started):
    out = {"is-enabled": "enabled\n", "is-active": "active\n",
           "show": f"ActiveEnterTimestamp=@{started:.0f}\n", "capture-pane": pane}
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: next(
        (v for k, v in out.items() if k in cmd), ""))


def test_remote_state_without_status_line(env, monkeypatch):
    home, _ = env
    _session(home, "Quoten-Post", os.getpid(), SID1, "rc-A:@0.%0")
    _session(home, "b", os.getpid(), SID2, "rs-A:@0.%0")
    _systemd(monkeypatch, "[12:17:38] Reconnected after 2s\n[12:20:01] Session failed: x\n",
             time.time() - 3600)
    r = projects.remote_state("A")
    assert (r.state, r.used, r.sessions, r.resumed) == ("", 1, ["Quoten-Post"], ["b"])
    assert "no status" in overview.remote_cell(r)
    r.started = time.time() - 5
    assert "starting" in overview.remote_cell(r)


def test_remote_state_without_status_block_after_a_reconnect(env, monkeypatch):
    home, _ = env
    _session(home, "Quoten-Post", os.getpid(), SID1, "rc-A:@0.%0")
    _systemd(monkeypatch, "Spawn mode: same-dir\n[22:39:59] Session failed: x\nR\n"
             "[21:05:04] Reconnected after 10m 23s\n", time.time() - 3600)
    r = projects.remote_state("A")
    assert (r.state, r.used, r.sessions) == ("Connected", 1, ["Quoten-Post"])
    assert "Connected" in overview.remote_cell(r)


def test_remote_state_from_status_line(env, monkeypatch):
    home, _ = env
    _session(home, "a", os.getpid(), SID1, "rc-A:@0.%0")
    _systemd(monkeypatch, "·✔︎· Connected · A · main\n    Capacity: 1/32 · New sessions ...\n"
             "    Fix the backup\nContinue coding in the Claude mobile app\n", time.time() - 3600)
    r = projects.remote_state("A")
    assert (r.state, r.used, r.sessions) == ("Connected", 1, ["Fix the backup"])


def test_restart_resumes_the_sessions(env):
    home, calls = env
    _session(home, "a", os.getpid(), SID1, "rc-A:@0.%0")
    _session(home, "b", os.getpid(), SID2, "rs-A:@0.%0")  # resumed already: stays
    ok, msg = projects.remote_action("A", "restart")
    assert ok and "1 session(s) resumed" in msg
    assert calls == [["systemctl", "--user", "restart", "hutkeeper-rc@A.service"],
                     ["systemctl", "--user", "start", f"hutkeeper-resume@A:{SID1}"]]


def _user_mode(home, mode):
    (home / ".claude").mkdir(exist_ok=True)
    (home / ".claude/settings.json").write_text(json.dumps({"permissions": {"defaultMode": mode}}))


def _local(home, name="A"):
    return home / f"Projects/{name}/.claude/settings.local.json"


def test_mode_follows_ruby_until_a_project_sets_its_own(env):
    home, _ = env
    assert projects.project_mode("A") == projects.Mode("default", "machine")  # nothing set at all
    _user_mode(home, "auto")
    assert projects.project_mode("A") == projects.Mode("auto", "machine")
    assert projects.set_mode("A", "plan") == (True, "New sessions of A start in Plan.")
    assert projects.project_mode("A") == projects.Mode("plan", "project")
    assert projects.set_mode("A", "auto")[0]
    assert projects.project_mode("A") == projects.Mode("auto", "machine")
    assert not _local(home).exists()  # it held nothing but the mode


def test_set_mode_keeps_the_rest_of_settings_local(env):
    home, _ = env
    _user_mode(home, "auto")
    _local(home).parent.mkdir()
    _local(home).write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}, "x": 1}))
    assert projects.set_mode("A", "acceptEdits")[0]
    assert json.loads(_local(home).read_text()) == {
        "permissions": {"allow": ["Bash(ls)"], "defaultMode": "acceptEdits"}, "x": 1}
    assert projects.set_mode("A", "auto")[0]
    assert json.loads(_local(home).read_text()) == {"permissions": {"allow": ["Bash(ls)"]}, "x": 1}
    _local(home).write_text("{ broken")
    ok, msg = projects.set_mode("A", "plan")
    assert not ok and "left alone" in msg and _local(home).read_text() == "{ broken"


def test_auto_only_from_the_machine(env):
    """Claude ignores auto (and bypass) from a project's own settings."""
    home, _ = env
    _user_mode(home, "default")
    _local(home).parent.mkdir()
    _local(home).write_text(json.dumps({"permissions": {"defaultMode": "auto"}}))
    assert projects.project_mode("A") == projects.Mode("default", "machine")
    ok, msg = projects.set_mode("A", "auto")
    assert not ok and "start in Ask" in msg and "~/.claude/settings.json" in msg
    _user_mode(home, "auto")
    (home / "Projects/A/.claude/settings.json").write_text(
        json.dumps({"permissions": {"defaultMode": "plan"}}))
    assert projects.project_mode("A") == projects.Mode("plan", "repo")
    ok, msg = projects.set_mode("A", "auto")
    assert not ok and "repo" in msg
    assert projects.set_mode("A", "acceptEdits")[0]  # the local file outranks the repo's
    assert projects.project_mode("A") == projects.Mode("acceptEdits", "project")


def test_set_mode_refuses_bad_names_and_modes(env):
    for name in ("../A", "C", ""):
        assert not projects.set_mode(name, "plan")[0]
    for mode in ("bypassPermissions", "dontAsk", ""):
        assert not projects.set_mode("A", mode)[0]


def test_create_with_mode(env):
    home, _ = env
    _user_mode(home, "auto")
    assert not manage.create("New", "empty", "bypassPermissions")[0]
    assert not (home / "Projects/New").exists()
    assert manage.create("New", "empty", "acceptEdits")[0]
    assert projects.project_mode("New") == projects.Mode("acceptEdits", "project")


def test_mode_post_and_overview(client, env):
    home, _ = env
    _user_mode(home, "auto")
    r = client.post("/project/A/mode", data={"mode": "plan"}, follow_redirects=False,
                    headers={**OWNER, "Origin": f"https://{HOST}"})
    assert r.status_code == 303 and projects.project_mode("A").mode == "plan"
    r = client.post("/project/A/mode", data={"mode": "auto"}, headers=OWNER)
    assert r.status_code == 403 and projects.project_mode("A").mode == "plan"  # not our page
    page = client.get("/", headers=OWNER).text
    assert 'action="/project/A/mode"' in page
    assert '<option value="plan" selected>Plan</option>' in page
    assert "This machine's default, for every project without a mode of its own: Auto" in page


def test_sessions_page_active_archive_and_activate(client, env, monkeypatch):
    home, calls = env
    on, off = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
    d = projects.transcript_dir(home / "Projects/A")
    d.mkdir(parents=True, exist_ok=True)
    for s in (on, off):
        (d / f"{s}.jsonl").write_text(json.dumps({"type": "user", "message": {"content": f"hi {s[:2]}"}}) + "\n")
    projects._write(projects.ledger_file(), {"A": {on: {"state": "active", "title": "Named <in> the app"},
                                                   off: {"state": "archived"}}})
    page = client.get("/project/A/sessions", headers=OWNER).text
    assert "Active (1)" in page and "Archive (1)" in page and "comes back" in page
    assert "Named &lt;in&gt; the app" in page and "hi 11" not in page and "hi 22" in page
    assert "Named &lt;in&gt; the app" in client.get(f"/project/A/sessions/{on}", headers=OWNER).text
    assert f'name="activate" value="{off}"' in page and f'name="activate" value="{on}"' not in page
    assert "Lost after an outage" not in client.get("/", headers=OWNER).text
    post = {"headers": {**OWNER, "Origin": f"https://{HOST}"}, "follow_redirects": False}
    r = client.post("/project/A/sessions/activate", data={"activate": off}, **post)
    assert r.status_code == 303 and "active+again" in r.headers["location"].replace("%20", "+")
    assert ["systemctl", "--user", "start", f"hutkeeper-resume@A:{off}"] in calls
    assert projects.session_states("A")[off] == "active"
    assert client.post("/project/A/sessions/activate", data={"activate": off}, headers=OWNER).status_code == 403


def test_admin_shows_claude_and_reconnects_for_the_owner_only(client, env, monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "_auth", (1e12, {
        "loggedIn": True, "email": "me@example.com", "subscriptionType": "max",
        "loginExpiresAt": "2099-01-01T00:00:00Z"}))
    page = client.get("/admin", headers=OWNER).text
    assert "Claude on this machine" in page and "me@example.com" in page and 'action="/admin/reconnect"' in page
    monkeypatch.setattr(projects, "reconnect", lambda: (True, "Reconnected: A."))
    post = {"headers": {**OWNER, "Origin": f"https://{HOST}"}, "follow_redirects": False}
    r = client.post("/admin/reconnect", data={"back": "/"}, **post)
    assert r.status_code == 303 and r.headers["location"].startswith("/?msg=Reconnected")
    assert client.post("/admin/reconnect", data={"back": "//evil"}, **post).headers["location"].startswith("/admin?")
    person("op@example.com", "operate")
    r = client.post("/admin/reconnect", headers={**as_("op@example.com"),
                                                 "Origin": f"https://{HOST}"})
    assert r.status_code == 403


LOST = ("\u2237 Remote Control disconnected \u2014 Trusted devices now required \u2014 run\n"
        "  /remote-control to start a new session\n")
PROMPT = "\u276f\xa0\n"


def test_needs_new_only_when_claude_says_so():
    assert projects._needs_new(LOST + PROMPT)
    assert not projects._needs_new("Remote Control disconnected \u2014 OAuth token unavailable\n" + PROMPT)
    assert not projects._needs_new(LOST + "/remote-control is active\n" + PROMPT)
    assert not projects._needs_new(LOST.replace("Trusted", "code 4090 Trusted") + PROMPT)  # archived


def _lost(home, monkeypatch, calls, screen):
    _session(home, "a", os.getpid(), SID1, "rs-A:@0.%0")
    monkeypatch.setattr(projects, "logged_out", lambda: False)
    monkeypatch.setattr(projects, "remote_state", lambda name, trusted=None: projects.Remote(
        enabled=name == "A", active=True, trusted=True, state="Ready"))
    monkeypatch.setattr(projects.time, "sleep", lambda s: None)
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "" if "capture-pane" not in cmd else
                        screen + ("/remote-control is active\n" if any("Enter" in c for c in calls) else ""))


def test_reconnect_starts_a_new_app_session_when_the_old_one_is_refused(env, monkeypatch):
    home, calls = env
    _lost(home, monkeypatch, calls, LOST + PROMPT)
    ok, msg = projects.reconnect()
    assert ok and msg.startswith("Reconnected: A")
    keys = ["tmux", "-L", f"rs-{SID1}", "send-keys"]
    assert calls == [[*keys, "-l", "/remote-control"], [*keys, "Enter"]]


def test_reconnect_types_nothing_over_a_draft(env, monkeypatch):
    home, calls = env
    _lost(home, monkeypatch, calls, LOST + "\u276f\xa0half a thought\n")
    ok, msg = projects.reconnect()
    assert not ok and "busy" in msg and calls == []


def test_reconnect_resumes_anew_for_any_other_reason(env, monkeypatch):
    home, calls = env
    _lost(home, monkeypatch, calls, "Remote Control disconnected \u2014 OAuth token unavailable\n" + PROMPT)
    assert projects.reconnect()[0]
    assert calls == [["systemctl", "--user", "restart", f"hutkeeper-resume@A:{SID1}"]]


def test_login_code_is_checked_and_passed_on_literally(env, monkeypatch):
    _, calls = env
    monkeypatch.setattr(manage, "login_running", lambda: True)
    assert not manage.login_code("x; rm -rf ~")[0]
    assert not manage.login_code("short")[0]
    code = "AbCdEf12345#state-xyz_9"
    assert manage.login_code(f"  {code}\n") == (True, "")
    assert calls[-2:] == [["tmux", "-L", "claude-login", "send-keys", "-t", "login", "-l", code],
                          ["tmux", "-L", "claude-login", "send-keys", "-t", "login", "Enter"]]


def test_delete_stops_when_remote_control_stays_on(env, monkeypatch):
    home, _ = env
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (False, "bus error"))
    ok, msg = manage.delete("A", "A", True)
    assert not ok and "bus error" in msg and (home / "Projects/A").is_dir()


def test_remote_control_without_a_folder_is_switched_off(env, monkeypatch):
    home, calls = env
    wants = home / ".config/systemd/user/default.target.wants"
    wants.mkdir(parents=True)
    for n in ("A", "Gone", "Moving"):
        (wants / f"hutkeeper-rc@{n}.service").touch()
    monkeypatch.setattr(projects, "_orphans", set())
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "")
    assert projects.drop_orphans() == [] and calls == []  # the first round only notes it
    (home / "Projects/Moving").mkdir()
    assert projects.drop_orphans() == ["Gone: folder is gone - Remote Control switched off"]
    assert calls == [["systemctl", "--user", "disable", "hutkeeper-rc@Gone.service"],
                     ["systemctl", "--user", "stop", "hutkeeper-rc@Gone.service"],
                     ["systemctl", "--user", "stop", "hutkeeper-resume@Gone:*"]]


def test_no_orphans_while_the_projects_folder_is_missing(env, monkeypatch):
    home, calls = env
    monkeypatch.setenv("HUTKEEPER_ROOT", str(home / "nowhere"))
    monkeypatch.setattr(projects, "_orphans", {"A"})
    monkeypatch.setattr(projects, "rc_units", lambda: {"A"})
    assert projects.drop_orphans() == [] and calls == []


def test_running_orphan_signs_off_first(env, monkeypatch):
    _, calls = env
    monkeypatch.setattr(projects, "_orphans", {"Gone"})
    monkeypatch.setattr(projects, "rc_units", lambda: {"Gone"})
    monkeypatch.setattr(projects, "run", lambda cmd, **kw:
                        "" if any("C-c" in c for c in calls) else "rc-Gone: 1 windows")
    projects.drop_orphans()
    assert [c[2] if c[0] == "systemctl" else c[-1] for c in calls] == ["disable", "C-c", "stop", "stop"]


def test_terminals_run_claude_in_the_foreground(env, monkeypatch):
    # a plain `timeout` makes Claude a background process: stopped, empty screen
    _, calls = env
    monkeypatch.setattr(manage, "login_running", lambda: False)
    manage.login_start()
    assert calls[-1][-1].startswith("timeout --foreground -s INT ")
    monkeypatch.setattr(manage, "setup_running", lambda name: False)
    monkeypatch.setattr(projects, "remote_state", lambda name: SimpleNamespace(active=False))
    manage.setup_start("B")
    assert calls[-1][-1].startswith("timeout --foreground -s INT ")


def test_login_screen_offers_the_link(client, env, monkeypatch):
    monkeypatch.setattr(manage, "login_screen", lambda: "Browser didn't open? Use the url below:\n"
                        "https://claude.ai/oauth/authorize?code=true&client_id=abc\n\nPaste code here >")
    monkeypatch.setattr(manage, "login_running", lambda: True)
    d = client.get("/admin/login/screen", headers=OWNER).json()
    assert d["links"] == ["https://claude.ai/oauth/authorize?code=true&client_id=abc"] and d["running"]
    person("op@example.com", "operate")
    assert client.get("/admin/login/screen", headers=as_("op@example.com")).status_code == 403


def test_overview_cards_and_the_fix_in_the_warning(client, env, monkeypatch):
    monkeypatch.setattr(projects, "_auth", (1e12, {"loggedIn": False}))
    page = client.get("/", headers=OWNER).text
    assert '<article class="pcard' in page and 'data-name="a"' in page and 'id="pfilter"' in page
    assert "Claude is not signed in on this machine" in page and 'href="/admin">Sign in' in page
    assert 'action="/admin/reconnect"' not in page  # without a login nothing to reconnect


def test_soft_submit_reads_the_action_attribute():
    """Remote Control's forms carry a field named "action", which shadows form.action:
    app.js posted to /[object HTMLInputElement] (2026-12-05, Start/Stop/Restart)."""
    js = (Path(web.__file__).parent / "static/app.js").read_text()
    assert ": form.action" not in js and "form.getAttribute('action')" in js


# --- Claude's first questions (26 December 2026): signed in with `claude auth login`, never
# started in a terminal - a resumed session waited there and never reached the app

def _first_start(home, done):
    d = json.loads((home / ".claude.json").read_text())
    (home / ".claude.json").write_text(json.dumps({**d, "hasCompletedOnboarding": done}))


@pytest.fixture
def signed_in(env, monkeypatch):
    monkeypatch.setattr(projects, "AUTH_TTL", 1e12)
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {"loggedIn": True}))
    monkeypatch.setattr(projects, "forget_auth", lambda: None)
    _first_start(env[0], False)
    return env


def test_first_start_is_open_only_when_that_is_clear(signed_in, monkeypatch):
    home, _ = signed_in
    assert projects.first_start_open()
    _first_start(home, True)
    assert not projects.first_start_open()
    (home / ".claude.json").write_text("{broken")
    assert not projects.first_start_open()
    (home / ".claude.json").unlink()
    assert projects.first_start_open()
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {}))
    assert not projects.first_start_open()  # no answer about the login: no alarm


def test_restart_does_not_end_sessions_that_could_not_come_back(signed_in, monkeypatch):
    home, calls = signed_in
    assert projects.remote_action("A", "restart")[0]  # nothing running: nothing to lose
    calls.clear()
    _session(home, "a", os.getpid(), SID1, "rc-A:@0.%0")
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "")
    ok, msg = projects.remote_action("A", "restart")
    assert not ok and "first questions" in msg and calls == []
    assert not projects.reconnect()[0] and calls == []
    _first_start(home, True)
    assert projects.remote_action("A", "restart")[0]
    assert ["systemctl", "--user", "start", f"hutkeeper-resume@A:{SID1}"] in calls


def test_a_session_waiting_at_a_question_shows_and_reconnects(signed_in, monkeypatch):
    home, calls = signed_in
    _first_start(home, True)
    started = [time.time() - 10]

    def run(cmd, **kw):
        if "list-units" in cmd and cmd[-1] == "hutkeeper-resume@A:*":
            return f"hutkeeper-resume@A:{SID1}.service loaded active running Claude session\n"
        if "ActiveEnterTimestamp" in cmd:
            return f"ActiveEnterTimestamp=@{started[0]:.0f}\n"
        return "enabled" if "is-enabled" in cmd else "active" if "is-active" in cmd else ""

    monkeypatch.setattr(projects, "run", run)
    assert projects.sessions("A") == []  # it may still be starting
    started[0] -= projects.BRIDGE_WITHIN
    assert [(s.id, s.resumed, s.unconnected) for s in projects.sessions("A")] == [(SID1, True, True)]
    assert projects.sessions("B") == []
    monkeypatch.setattr(projects, "parse_pane", lambda pane: ("Ready", 0, 32, []))
    assert projects.remote_state("A").unconnected == [SID1[:8]]
    ok, msg = projects.reconnect()
    assert ok and calls == [["systemctl", "--user", "restart", f"hutkeeper-resume@A:{SID1}"]]
    _session(home, "a", os.getpid(), SID1, "rs-A:@0.%0")  # it goes on: once, from its own file
    assert [s.unconnected for s in projects.sessions("A")] == [False]


def test_the_terminal_asks_what_is_still_open(signed_in, monkeypatch):
    home, calls = signed_in
    monkeypatch.setattr(manage, "_first", False)
    monkeypatch.setattr(manage, "login_running", lambda: False)
    manage.login_start()  # signed in already: only the questions
    assert "auth login" not in calls[-1][-1] and " claude;" in calls[-1][-1] and manage.login_asks_first()
    assert not manage.login_done("")
    _first_start(home, True)
    assert manage.login_done("Trust this folder?")  # Claude would run on: done all the same
    manage.login_start()  # signing in again, nothing else open
    assert "auth login" in calls[-1][-1] and "&&" not in calls[-1][-1]
    assert not manage.login_done("Paste code here") and manage.login_done(f"ok\n{manage.LOGIN_END}")
    _first_start(home, False)
    monkeypatch.setattr(projects, "_auth", (time.monotonic(), {"loggedIn": False}))
    manage.login_start()  # a new machine: both, one after the other
    assert "auth login --claudeai && timeout" in calls[-1][-1]


def test_first_questions_on_the_pages(client, signed_in, monkeypatch):
    home, calls = signed_in
    assert "first questions" in client.get("/", headers=OWNER).text
    page = client.get("/admin", headers=OWNER).text
    assert "first questions open" in page and 'action="/admin/reconnect"' not in page
    monkeypatch.setattr(manage, "_first", True)
    monkeypatch.setattr(manage, "login_running", lambda: True)
    monkeypatch.setattr(manage, "login_screen", lambda: "Choose <b> the text style")
    page = client.get("/admin/login", headers=OWNER).text
    assert "Choose &lt;b&gt; the text style" in page and 'name="key" value="enter"' in page
    post = {"headers": {**OWNER, "Origin": f"https://{HOST}"}, "follow_redirects": False}
    calls.clear()
    assert client.post("/admin/login/key", data={"key": "down"}, **post).status_code == 303
    client.post("/admin/login/key", data={"key": "C-c"}, **post)
    assert calls == [["tmux", "-L", "claude-login", "send-keys", "-t", "login", "Down"]]
    person("op@example.com", "operate")
    r = client.post("/admin/login/key", data={"key": "enter"}, headers={**as_("op@example.com"), "Origin": f"https://{HOST}"})
    assert r.status_code == 403 and len(calls) == 1
    _first_start(home, True)
    assert "first questions" not in client.get("/", headers=OWNER).text
