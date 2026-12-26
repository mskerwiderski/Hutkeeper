import json
import time

import pytest
from starlette.testclient import TestClient

from hutkeeper import auth, outside, outside_web, projects, web

OUT = "https://hutkeeper-files.example.ts.net"
TAILNET = "https://hut.example.ts.net"
ME = "owner@example.com"
OWNER = {"Tailscale-User-Login": ME, "Origin": TAILNET}
OP = {"Tailscale-User-Login": "op@example.com", "Origin": TAILNET}
VIEW = {"Tailscale-User-Login": "v@example.com", "Origin": TAILNET}


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "Projects/A").mkdir(parents=True)
    (tmp_path / "Files/A").mkdir(parents=True)
    (tmp_path / "Files/A/report.pdf").write_bytes(b"%PDF-1.4 x")
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path / "Projects"))
    monkeypatch.setenv("HUTKEEPER_FILES", str(tmp_path / "Files"))
    monkeypatch.setenv("HUTKEEPER_OUTSIDE", str(tmp_path / "outside.json"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"users": {"op@example.com": "operate", "v@example.com": "view",
                                           "no@example.com": "operate"},
                                 "outside": ["op@example.com", "v@example.com", "gone@example.com"]}))
    monkeypatch.setenv("HUTKEEPER_USERS", str(users))
    calls = []
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: (calls.append(cmd), "")[1])
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (calls.append(cmd), (True, ""))[1])
    return tmp_path, calls


@pytest.fixture
def out(env):
    return TestClient(outside_web.app, base_url=OUT)


@pytest.fixture
def tailnet(env):
    return TestClient(web.app, base_url=TAILNET)


def ask(out, login=ME):
    return out.post("/-/signin", data={"login": login}, headers={"Origin": OUT}, follow_redirects=False)


def sign_in(out, tailnet, login=ME, headers=OWNER) -> str:
    """The whole way in: name the login out there, allow it as that login in
    the tailnet, pick up the session."""
    r = ask(out, login)
    assert r.status_code == 303 and outside_web.ASKED in r.cookies
    [w] = outside.waiting(login)
    assert w.code in out.get("/-/signin").text and login in out.get("/-/signin").text
    assert out.get("/-/signin/wait").json() == {"state": "waiting"}
    r = tailnet.post("/signins/allow", data={"id": w.id}, headers=headers, follow_redirects=False)
    assert r.status_code == 303
    r = out.get("/-/signin/wait")
    assert r.json() == {"state": "allowed"} and outside_web.COOKIE in r.cookies
    return w.code


# --- who may --------------------------------------------------------------------------

def test_the_right_besides_the_role(env):
    tmp, _ = env
    assert auth.outside_logins() == {ME, "op@example.com", "v@example.com"}  # not one without a role
    assert auth.may_outside(" Op@Example.com ") and not auth.may_outside("no@example.com")
    assert auth.set_outside("no@example.com", True)[0] and auth.may_outside("no@example.com")
    assert auth.set_outside("op@example.com", False)[0] and not auth.may_outside("op@example.com")
    assert not auth.set_outside(ME, False)[0] and auth.may_outside(ME)
    assert not auth.set_outside("x@example.com", True)[0]
    auth.remove_user("no@example.com")
    assert not auth.may_outside("no@example.com")
    data = json.loads((tmp / "users.json").read_text())
    assert data["outside"] == ["v@example.com"] and "no@example.com" not in data["users"]


# --- the state ------------------------------------------------------------------------

def test_ask_allow_session_only_hashes_kept(env):
    tmp, _ = env
    token, code = outside.ask("Op@example.com", "203.0.113.5", "Edge")
    assert len(code) == 7 and code[3] == "-" and outside.request_of(token) == (code, "op@example.com")
    [w] = outside.waiting("op@example.com")
    assert (w.ip, w.agent, w.login) == ("203.0.113.5", "Edge", "op@example.com")
    assert outside.waiting(ME) == []
    assert outside.poll(token) == ("waiting", "")
    assert not outside.answer(w.id, True, ME)  # not the owner's to answer
    assert outside.answer(w.id, True, "op@example.com")
    state, session = outside.poll(token)
    assert state == "allowed" and outside.login_of(session) == "op@example.com"
    assert outside.poll(token) == ("gone", "")  # once
    text = (tmp / "outside.json").read_text()
    assert token not in text and session not in text
    assert (tmp / "outside.json").stat().st_mode & 0o777 == 0o600
    [s] = outside.sessions("op@example.com")
    assert outside.sessions(ME) == []
    assert not outside.end(s.id, of=ME) and outside.end(s.id, of="op@example.com")
    assert outside.login_of(session) is None


def test_deny_limits_and_expiry(env, monkeypatch):
    token, _ = outside.ask(ME, "", "")
    outside.answer(outside.waiting(ME)[0].id, False, ME)
    assert outside.poll(token) == ("denied", "") and outside.poll(token) == ("gone", "")
    for _ in range(outside.MAX_PER_LOGIN):
        assert outside.ask(ME, "", "")
    assert outside.ask(ME, "", "") is None  # this login has enough waiting
    assert outside.ask("op@example.com", "", "") and outside.ask("op@example.com", "", "")
    assert outside.ask("v@example.com", "", "") is None  # five wait in all
    now = time.time()
    monkeypatch.setattr(outside.time, "time", lambda: now + outside.REQUEST_MINUTES * 60 + 1)
    assert outside.waiting(ME) == [] and outside.ask(ME, "", "")
    t2, _ = outside.ask(ME, "", "")
    outside.answer(next(w.id for w in outside.waiting(ME) if outside.request_of(t2)[0] == w.code), True, ME)
    _, session = outside.poll(t2)
    monkeypatch.setattr(outside.time, "time", lambda: now + 13 * 3600)
    assert outside.login_of(session) is None and outside.sessions() == []


def test_node_without_tailscaled_asks_nothing(env):
    _, calls = env
    n = outside.node()
    assert (n.on, n.running, n.state, n.funnel) == (False, False, "", False)
    assert not any(c[0] == "tailscale" for c in calls)
    assert outside.connect("hunter2") == (False, "That is no Tailscale auth key (tskey-auth-…).")


def test_connect_keeps_the_key_out_of_messages(env, monkeypatch):
    _, calls = env
    key = "tskey-auth-k123456789-ABCDEFGHIJ"
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (calls.append(cmd), (False, f"bad key {key}"))[1])
    ok, msg = outside.connect(key)
    assert not ok and key not in msg
    assert calls[-1][1].startswith("--socket=") and "--hostname=hutkeeper-files" in calls[-1]
    assert "--accept-dns=false" in calls[-1]


# --- the outside process ----------------------------------------------------------------

def test_nothing_without_a_session_and_no_header_counts(out):
    owner = {"Tailscale-User-Login": ME, "Origin": OUT}
    for url in ("/files", "/files/A/report.pdf", "/files/-/trash", "/"):
        r = out.get(url, headers=owner, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] in ("/-/signin", "/files"), url
    r = out.post("/files/-/delete", data={"f": "A/report.pdf"}, headers=owner)
    assert r.status_code == 401
    r = out.post("/files/-/upload", params={"dir": "A", "path": "x.txt"}, content=b"x", headers=owner)
    assert r.status_code == 401
    r = out.get("/-/signin")
    assert 'name="login"' in r.text
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_only_logins_with_the_right_get_a_code(out):
    for login in ("no@example.com", "stranger@example.com", "gone@example.com", ""):
        r = ask(out, login)
        assert r.status_code == 303 and "may%20not%20sign%20in" in r.headers["location"], login
        assert outside_web.ASKED not in r.cookies
    assert not any(outside.waiting(x) for x in ("no@example.com", "stranger@example.com", "gone@example.com"))
    assert out.post("/-/signin", data={"login": ME}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_only_files_out_there(out, tailnet):
    sign_in(out, tailnet)
    for url in ("/project/A/trust", "/admin", "/outside", "/signins", "/plugins", "/trash", "/project/A/sessions"):
        assert out.get(url).status_code == 404, url
    assert out.post("/project/A/rc", data={"action": "off"}, headers={"Origin": OUT}).status_code in (404, 405)


def test_signed_in_browser_uses_files(out, tailnet, env):
    tmp, _ = env
    code = sign_in(out, tailnet)
    text = out.get("/files/A").text
    assert 'href="/-/signout"' in text and 'href="/plugins"' not in text and 'href="/admin"' not in text
    assert code not in text and 'href="/signins"' not in text  # nothing of the tailnet side out there
    assert out.get("/files/A/report.pdf").content.startswith(b"%PDF")
    r = out.post("/files/-/upload", params={"dir": "A", "path": "Lohn/2026-09.pdf"}, content=b"%PDF",
                 headers={"Origin": OUT})
    assert r.status_code == 200 and (tmp / "Files/A/Lohn/2026-09.pdf").exists()
    r = out.post("/files/-/rename", data={"f": "A/Lohn", "name": "Gehalt"}, headers={"Origin": OUT},
                 follow_redirects=False)
    assert r.status_code == 303 and (tmp / "Files/A/Gehalt/2026-09.pdf").exists()
    r = out.post("/files/-/mkdir", data={"dir": "A", "name": "Posts"}, headers={"Origin": OUT},
                 follow_redirects=False)
    assert r.status_code == 303 and (tmp / "Files/A/Posts").is_dir()
    r = out.post("/files/-/delete", data={"f": "A/report.pdf"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and (tmp / "Files/A/report.pdf").exists()
    r = out.post("/-/signout", headers={"Origin": OUT}, follow_redirects=False)
    assert r.status_code == 303 and outside.sessions() == []
    assert out.get("/files", follow_redirects=False).status_code == 303


def test_a_view_login_out_there_only_looks(out, tailnet, env):
    tmp, _ = env
    sign_in(out, tailnet, "v@example.com", VIEW)
    assert out.get("/files/A/report.pdf").status_code == 200
    assert 'data-rename="' not in out.get("/files/A").text
    r = out.post("/files/-/delete", data={"f": "A/report.pdf"}, headers={"Origin": OUT})
    assert r.status_code == 403 and (tmp / "Files/A/report.pdf").exists()


def test_taking_the_right_away_ends_the_session(out, tailnet):
    sign_in(out, tailnet, "op@example.com", OP)
    assert out.get("/files/A", follow_redirects=False).status_code == 200
    r = tailnet.post("/admin/outside", data={"login": "op@example.com"}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and not auth.may_outside("op@example.com")
    assert out.get("/files/A", follow_redirects=False).status_code == 303 and outside.sessions() == []


def test_denied_browser_starts_over(out, tailnet):
    ask(out)
    tailnet.post("/signins/deny", data={"id": outside.waiting(ME)[0].id}, headers=OWNER)
    assert out.get("/-/signin/wait").json() == {"state": "denied"}
    assert "Ask to sign in" in out.get("/-/signin").text


# --- the tailnet side -------------------------------------------------------------------

def test_a_request_shows_for_its_login_alone(out, tailnet):
    ask(out, "op@example.com")
    [w] = outside.waiting("op@example.com")
    assert w.code in tailnet.get("/files", headers=OP).text  # the banner, on every page
    page = tailnet.get("/signins", headers=OP).text
    assert w.code in page and 'action="/signins/allow"' in page
    for other in (OWNER, VIEW):
        assert w.code not in tailnet.get("/files", headers=other).text
        assert w.code not in tailnet.get("/signins", headers=other).text
        tailnet.post("/signins/allow", data={"id": w.id}, headers=other)
    assert w.code not in tailnet.get("/outside", headers=OWNER).text
    assert outside.waiting("op@example.com")  # neither of them could let it in
    no = {"Tailscale-User-Login": "no@example.com", "Origin": TAILNET}
    assert tailnet.get("/signins", headers=no).status_code == 403
    assert tailnet.post("/signins/allow", data={"id": w.id},
                        headers={**OP, "Origin": "https://evil.example"}).status_code == 403
    assert outside.waiting("op@example.com")


def test_admin_ticks_and_owner_ends_any_session(out, tailnet, env):
    _, calls = env
    page = tailnet.get("/admin", headers=OWNER).text
    assert page.count('action="/admin/outside"') == 3 and page.count(" checked ") == 2
    assert tailnet.post("/admin/outside", data={"login": "no@example.com", "on": "1"}, headers=OP).status_code == 403
    sign_in(out, tailnet, "op@example.com", OP)
    page = tailnet.get("/outside", headers=OWNER).text
    assert "op@example.com" in page and "Signed in from outside" in page
    assert tailnet.get("/outside", headers=OP).status_code == 403
    [s] = outside.sessions()
    tailnet.post("/signins/end", data={"id": s.id}, headers=VIEW)  # not v's to end
    assert outside.sessions()
    r = tailnet.post("/outside/end", data={"all": "1"}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and outside.sessions() == []
    tailnet.post("/outside/switch", data={"on": "1"}, headers=OWNER)
    assert ["systemctl", "--user", "enable", "--now", *outside.UNITS] in calls
    tailnet.post("/outside/switch", data={"on": "0"}, headers=OWNER)
    assert ["systemctl", "--user", "disable", "--now", *outside.UNITS] in calls


def test_the_browser_takes_its_request_back(out, tailnet):
    ask(out)
    [w] = outside.waiting(ME)
    assert 'action="/-/signin/cancel"' in out.get("/-/signin").text
    assert out.post("/-/signin/cancel", headers={"Origin": "https://evil.example"}).status_code == 403
    assert outside.waiting(ME)
    r = out.post("/-/signin/cancel", headers={"Origin": OUT}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/-/signin"
    assert outside.waiting(ME) == [] and w.code not in tailnet.get("/files", headers=OWNER).text
    assert 'name="login"' in out.get("/-/signin").text  # back to naming a login
    assert out.get("/-/signin/wait").json() == {"state": "gone"}
