import time

import pytest
from starlette.routing import Mount
from starlette.testclient import TestClient

from conftest import as_, person
from hutkeeper import auth, outside, outside_web, projects, web

OUT = "https://hutkeeper-files.example.ts.net"
TAILNET = "https://hut.example.ts.net"
ME = "owner@example.com"
OWNER = {**as_(ME), "Origin": TAILNET}
OP = {**as_("op@example.com"), "Origin": TAILNET}
VIEW = {**as_("v@example.com"), "Origin": TAILNET}


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "Projects/A").mkdir(parents=True)
    (tmp_path / "Files/A").mkdir(parents=True)
    (tmp_path / "Files/A/report.pdf").write_bytes(b"%PDF-1.4 x")
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path / "Projects"))
    monkeypatch.setenv("HUTKEEPER_FILES", str(tmp_path / "Files"))
    monkeypatch.setattr(outside, "TAILSCALED", tmp_path / "Files")  # there is one
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    person(ME, "owner", outside=True)
    person("op@example.com", "operate", outside=True)
    person("v@example.com", "view", outside=True)
    person("no@example.com", "operate")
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


def ask(out, login=ME, **more):
    return out.post("/-/signin", data={"login": login, **more}, headers={"Origin": OUT}, follow_redirects=False)


def sign_in(out, tailnet, login=ME, headers=OWNER) -> str:
    """The whole way in: name the login out there, allow it as that login in
    the tailnet, pick up the session."""
    r = ask(out, login)
    assert r.status_code == 303 and outside_web.ASKED in r.cookies
    [w] = outside.waiting(login)
    assert w.code in out.get("/-/signin").text and login in out.get("/-/signin").text
    assert out.get("/-/signin/wait").json() == {"state": "waiting", "to": ""}
    r = tailnet.post("/signins/allow", data={"id": w.id}, headers=headers, follow_redirects=False)
    assert r.status_code == 303
    r = out.get("/-/signin/wait")
    assert r.json() == {"state": "allowed", "to": "/files"} and outside_web.COOKIE in r.cookies
    return w.code


# --- who may --------------------------------------------------------------------------

def test_the_right_besides_the_role(env):
    assert auth.may_outside(" Op@Example.com ") and not auth.may_outside("no@example.com")
    assert auth.set_outside("no@example.com", True)[0] and auth.may_outside("no@example.com")
    assert auth.set_outside("op@example.com", False)[0] and not auth.may_outside("op@example.com")
    assert not auth.set_outside("x@example.com", True)[0]
    auth.set_blocked("no@example.com", True)
    assert not auth.may_outside("no@example.com")


# --- the state ------------------------------------------------------------------------

def test_ask_allow_session_only_hashes_kept(env):
    token, code = outside.ask("Op@example.com", "203.0.113.5", "Edge")
    assert len(code) == 7 and code[3] == "-" and outside.request_of(token) == (code, "op@example.com")
    [w] = outside.waiting("op@example.com")
    assert (w.ip, w.agent, w.login) == ("203.0.113.5", "Edge", "op@example.com")
    assert outside.waiting(ME) == []
    assert outside.poll(token) == ("waiting", "", "")
    assert not outside.answer(w.id, True, ME)  # not the owner's to answer
    assert outside.answer(w.id, True, "op@example.com")
    state, session, to = outside.poll(token)
    assert (state, to) == ("allowed", "/files") and outside.login_of(session) == "op@example.com"
    assert outside.poll(token)[0] == "gone"  # once
    with auth.db() as c:
        text = "\n".join(c.iterdump())
    assert "op@example.com" in text and token not in text and session not in text
    [s] = outside.sessions("op@example.com")
    assert outside.sessions(ME) == []
    assert not outside.end(s.id, of=ME) and outside.end(s.id, of="op@example.com")
    assert outside.login_of(session) is None


def test_deny_limits_and_expiry(env, monkeypatch):
    token, _ = outside.ask(ME, "", "")
    outside.answer(outside.waiting(ME)[0].id, False, ME)
    assert outside.poll(token)[0] == "denied" and outside.poll(token)[0] == "gone"
    for _ in range(outside.MAX_PER_LOGIN):
        assert outside.ask(ME, "", "")
    assert outside.ask(ME, "", "") is None  # this login has enough waiting
    monkeypatch.setattr(outside, "MAX_WAITING", 5)
    assert outside.ask("op@example.com", "", "") and outside.ask("op@example.com", "", "")
    assert outside.ask("v@example.com", "", "") is None  # five wait in all
    now = time.time()
    monkeypatch.setattr(outside.time, "time", lambda: now + outside.REQUEST_MINUTES * 60 + 1)
    assert outside.waiting(ME) == [] and outside.ask(ME, "", "")
    t2, _ = outside.ask(ME, "", "")
    outside.answer(next(w.id for w in outside.waiting(ME) if outside.request_of(t2)[0] == w.code), True, ME)
    session = outside.poll(t2)[1]
    monkeypatch.setattr(outside.time, "time", lambda: now + 13 * 3600)
    assert outside.login_of(session) is None and outside.sessions() == []


def test_one_address_asks_only_so_often(env):
    for i in range(outside.MAX_PER_ADDRESS):
        assert outside.ask(f"x{i}", "203.0.113.5", "")
    assert outside.ask(ME, "203.0.113.5", "") is None and outside.ask(ME, "203.0.113.6", "")


def test_allowed_but_the_right_went_before_the_browser_came_back(env):
    token, _ = outside.ask("op@example.com", "", "")
    outside.answer(outside.waiting("op@example.com")[0].id, True, "op@example.com")
    with auth.db(write=True) as c:
        c.execute("UPDATE accounts SET outside = 0 WHERE name = 'op@example.com'")
    assert outside.poll(token)[0] == "denied" and outside.sessions() == []


@pytest.mark.parametrize("end", [
    lambda n: auth.set_outside(n, False), lambda n: auth.set_blocked(n, True), auth.delete, auth.reset_access,
    auth.end_sessions])
def test_whatever_ends_an_accounts_sessions_ends_those_out_there(env, end):
    n = "op@example.com"
    token, _ = outside.ask(n, "", "")
    outside.answer(outside.waiting(n)[0].id, True, n)
    session = outside.poll(token)[1]
    waits, _ = outside.ask(n, "", "")
    assert outside.login_of(session) == n
    end(n)
    assert outside.login_of(session) is None and outside.request_of(waits) == ("", "")
    if end not in (auth.delete, auth.reset_access):  # nor does it come back with the right
        auth.set_outside(n, True)
        auth.set_blocked(n, False)
        assert outside.login_of(session) is None and outside.sessions() == []


def test_a_database_of_the_version_before_gets_the_tables(accounts):
    person(ME, "owner")
    with auth.db(write=True) as c:
        c.execute("DROP TABLE outside_requests")
        c.execute("DROP TABLE outside_sessions")
        c.execute("PRAGMA user_version = 1")
    assert outside.sessions() == [] and outside.waiting(ME) == [] and auth.account(ME)


def test_no_tailscale_no_switch(env, monkeypatch, tmp_path):
    monkeypatch.setattr(outside, "TAILSCALED", tmp_path / "nowhere")
    ok, msg = outside.switch(True)
    assert not ok and "Tailscale" in msg and not env[1]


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
    owner = {**as_(ME), "Origin": OUT}
    for url in ("/files", "/files/A/report.pdf", "/files/-/trash", "/"):
        r = out.get(url, headers=owner, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/-/signin"), url
    r = out.post("/files/-/delete", data={"f": "A/report.pdf"}, headers=owner)
    assert r.status_code == 401
    r = out.post("/files/-/upload", params={"dir": "A", "path": "x.txt"}, content=b"x", headers=owner)
    assert r.status_code == 401
    r = out.get("/-/signin")
    assert 'name="login"' in r.text
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_every_route_is_closed_but_the_sign_in(out):
    n = 0
    for r in outside_web.pages.routes:
        if isinstance(r, Mount):
            continue
        for method in r.methods - {"HEAD"}:
            path = r.path.replace("{project}", "A").replace("{path:path}", "report.pdf")
            a = out.request(method, path, headers={"Origin": OUT}, follow_redirects=False)
            n += 1
            if path.startswith("/-/signin"):
                assert a.status_code in (200, 303), path
            elif method == "GET":
                assert a.status_code == 303 and a.headers["location"].startswith("/-/signin"), path
            else:
                assert a.status_code == 401, path
    assert n > 10
    assert out.post("/-/signin", content=b"x" * 70_000, headers={"Origin": OUT}).status_code == 413


def test_a_session_of_one_side_counts_nothing_on_the_other(out, tailnet):
    inside = as_(ME)["Cookie"].split("=", 1)[1]
    for name in ("__Host-hutkeeper", outside_web.COOKIE):
        r = out.get("/files", headers={"Cookie": f"{name}={inside}"}, follow_redirects=False)
        assert r.status_code == 303, name
    sign_in(out, tailnet)
    token = out.cookies[outside_web.COOKIE]
    for name in ("__Host-hutkeeper", outside_web.COOKIE):
        r = TestClient(web.app, base_url=TAILNET).get("/files", headers={"Cookie": f"{name}={token}"},
                                                      follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"].startswith("/signin"), name


def test_a_link_to_a_file_opens_after_signing_in(out, tailnet):
    r = out.get("/files/A/report.pdf?view", follow_redirects=False)
    assert 'name="next" value="/files/A/report.pdf?view"' in out.get(r.headers["location"]).text
    for to, lands in (("/files/A/report.pdf?view", "/files/A/report.pdf?view"), ("https://evil.example", "/files"),
                      ("//evil.example/files", "/files"), ("/-/signout", "/files")):
        ask(out, next=to)
        outside.answer(outside.waiting(ME)[0].id, True, ME)
        r = out.get("/-/signin/wait?go=1", follow_redirects=False)  # as without JavaScript
        assert r.status_code == 303 and r.headers["location"] == lands
        cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith(outside_web.COOKIE)).lower()
        assert all(x in cookie for x in ("path=/", "secure", "httponly", "samesite=lax")) and "max-age" not in cookie
        out.cookies.clear()


def test_nobody_learns_out_there_who_has_an_account(out, tailnet):
    pages = []
    for login in (ME, "no@example.com", "stranger@example.com"):
        r = ask(out, login)
        assert r.status_code == 303 and r.headers["location"] == "/-/signin", login
        text = out.get("/-/signin").text
        code = outside.request_of(out.cookies[outside_web.ASKED])[0]
        assert code in text and out.get("/-/signin/wait").json() == {"state": "waiting", "to": ""}
        pages.append(text.replace(code, "").replace(login, ""))
        out.cookies.clear()
    assert len(set(pages)) == 1
    assert outside.waiting(ME) and not outside.waiting("no@example.com") and not outside.waiting("stranger@example.com")
    auth.set_outside("no@example.com", True)  # a request from before the right stays unanswerable
    auth.create("stranger@example.com", "view")
    assert not outside.waiting("no@example.com") and not outside.waiting("stranger@example.com")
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
    r = tailnet.post("/admin/account/outside", data={"name": "op@example.com"}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and not auth.may_outside("op@example.com")
    assert out.get("/files/A", follow_redirects=False).status_code == 303 and outside.sessions() == []


def test_denied_browser_starts_over(out, tailnet):
    ask(out)
    tailnet.post("/signins/deny", data={"id": outside.waiting(ME)[0].id}, headers=OWNER)
    r = out.get("/-/signin/wait").json()
    assert r["state"] == "denied"
    text = out.get(r["to"]).text
    assert "Ask to sign in" in text and "was denied" in text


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
    no = {**as_("no@example.com"), "Origin": TAILNET}
    assert tailnet.get("/signins", headers=no).status_code == 403
    assert tailnet.post("/signins/allow", data={"id": w.id},
                        headers={**OP, "Origin": "https://evil.example"}).status_code == 403
    assert outside.waiting("op@example.com")


def test_admin_ticks_and_owner_ends_any_session(out, tailnet, env):
    _, calls = env
    page = tailnet.get("/admin", headers=OWNER).text
    assert page.count('action="/admin/account/outside"') == 4 and page.count(" checked ") == 3
    assert tailnet.post("/admin/account/outside", data={"name": "no@example.com", "on": "1"}, headers=OP).status_code == 403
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
    assert out.get("/-/signin/wait").json()["state"] == "gone"
