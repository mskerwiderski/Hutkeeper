import re
import time
from pathlib import Path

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


def code_on(out, **params) -> str:
    """What the page out there shows."""
    return re.search(r'signin-code mono">([A-Z0-9]{4}-[A-Z0-9]{4})<', out.get("/-/signin", params=params).text)[1]


def sign_in(out, tailnet, headers=OWNER, **params) -> str:
    """The whole way in: read the code out there, type it inside, pick up the session."""
    code = code_on(out, **params)
    assert out.get("/-/signin/wait").json() == {"to": ""} and outside_web.COOKIE not in out.cookies
    r = tailnet.post("/signins/allow", data={"code": code.lower().replace("-", " ")}, headers=headers, follow_redirects=False)
    assert r.status_code == 303 and "within%20seconds" in r.headers["location"]
    r = out.get("/-/signin/wait", params=params)
    assert r.json()["to"].startswith("/files") and outside_web.COOKIE in out.cookies
    return code


def enter(login=ME, agent="Edge") -> str:
    """... without the pages: the session token."""
    token = outside.new_token()
    assert outside.allow(outside.code_of(token), login)
    return outside.enter(token, "203.0.113.5", agent)


# --- who may --------------------------------------------------------------------------

def test_the_right_besides_the_role(env):
    assert auth.may_outside(" Op@Example.com ") and not auth.may_outside("no@example.com")
    assert auth.set_outside("no@example.com", True)[0] and auth.may_outside("no@example.com")
    assert auth.set_outside("op@example.com", False)[0] and not auth.may_outside("op@example.com")
    assert not auth.set_outside("x@example.com", True)[0]
    auth.set_blocked("no@example.com", True)
    assert not auth.may_outside("no@example.com")


# --- the state ------------------------------------------------------------------------

def test_a_typed_code_lets_one_browser_in_once(env):
    token, other = outside.new_token(), outside.new_token()
    code = outside.code_of(token)
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", code) and code != outside.code_of(other)
    assert outside.enter(token, "", "") == ""
    assert outside.allow(code, " Op@example.com ")
    assert outside.enter(other, "", "") == ""
    session = outside.enter(token, "203.0.113.5", "Edge")
    assert outside.login_of(session) == "op@example.com" and outside.enter(token, "", "") == ""
    with auth.db() as c:
        text = "\n".join(c.iterdump())
    assert "op@example.com" in text and not any(x in text for x in (token, session, code, code.replace("-", "")))
    [s] = outside.sessions("op@example.com")
    assert (s.ip, s.agent) == ("203.0.113.5", "Edge") and outside.sessions(ME) == []
    assert not outside.end(s.id, of=ME) and outside.end(s.id, of="op@example.com")
    assert outside.login_of(session) is None


def test_codes_and_sessions_end(env, monkeypatch):
    now, token, session = time.time(), outside.new_token(), enter()
    code = outside.code_of(token)
    assert outside.allow(code, ME)
    monkeypatch.setattr(outside.time, "time", lambda: now + outside.CODE_MINUTES * 60 + 2)
    assert outside.code_of(token) == "" and outside.enter(token, "", "") == ""
    with auth.db() as c:  # typed, but its time is over
        assert not c.execute("SELECT 1 FROM outside_codes WHERE expires > ?", (outside.time.time(),)).fetchone()
    assert outside.login_of(session) == ME
    monkeypatch.setattr(outside.time, "time", lambda: now + 13 * 3600)
    assert outside.login_of(session) is None and outside.sessions() == []


@pytest.mark.parametrize("token", ["", "x", ".", "1.x", "99999999999." + "a" * 43, "\u0661." + "a" * 43])
def test_made_up_tokens_have_no_code(env, token):
    assert outside.code_of(token) == "" and outside.enter(token, "", "") == ""


def test_who_may_type_a_code(env):
    code = outside.code_of(outside.new_token())
    assert not outside.allow(code, "no@example.com") and not outside.allow(code, "x@example.com")
    assert not outside.allow("ABC", ME) and not outside.allow("", ME) and not outside.allow("ABCD-EFG1", ME)
    auth.set_blocked("op@example.com", True)
    assert not outside.allow(code, "op@example.com")


@pytest.mark.parametrize("end", [
    lambda n: auth.set_outside(n, False), lambda n: auth.set_blocked(n, True), auth.delete, auth.reset_access,
    auth.end_sessions])
def test_whatever_ends_an_accounts_sessions_ends_those_out_there(env, end):
    n, token = "op@example.com", outside.new_token()
    session = enter(n)
    assert outside.allow(outside.code_of(token), n) and outside.login_of(session) == n
    end(n)
    assert outside.login_of(session) is None and outside.enter(token, "", "") == ""
    if end is not auth.delete:  # nor does it come back with the right
        auth.set_outside(n, True)
        auth.set_blocked(n, False)
        assert outside.login_of(session) is None and outside.enter(token, "", "") == "" and outside.sessions() == []


def test_a_database_of_the_version_before_gets_the_tables(accounts):
    person(ME, "owner", outside=True)
    with auth.db(write=True) as c:
        c.execute("DROP TABLE outside_codes")
        c.execute("DROP TABLE outside_sessions")
        c.execute("PRAGMA user_version = 1")
    assert outside.sessions() == [] and enter() and auth.account(ME)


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
    seen = []

    def act(cmd, **kw):
        calls.append(cmd)
        f = next(x for x in cmd if x.startswith("--auth-key=")).removeprefix("--auth-key=file:")
        seen.append((Path(f).read_text(), Path(f).stat().st_mode & 0o777, f))
        return False, f"bad key {key}"
    monkeypatch.setattr(projects, "act", act)
    ok, msg = outside.connect(key)
    assert not ok and key not in msg and not any(key in x for x in calls[-1])  # nor on the command line
    assert seen[0][:2] == (key, 0o600) and not Path(seen[0][2]).exists()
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
    assert "signin-code" in r.text and r.headers["cache-control"] == "no-store"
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
    assert out.get("/-/signin").status_code == 200 and out.get("/-/signin/nothing").status_code == 404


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
    assert 'data-wait="/-/signin/wait?next=/files/A/report.pdf%3Fview"' in out.get(r.headers["location"]).text
    for to, lands in (("/files/A/report.pdf?view", "/files/A/report.pdf?view"), ("https://evil.example", "/files"),
                      ("//evil.example/files", "/files"), ("/-/signout", "/files")):
        assert outside.allow(code_on(out, next=to), ME)
        r = out.get("/-/signin/wait", params={"next": to, "go": "1"}, follow_redirects=False)  # as without JavaScript
        assert r.status_code == 303 and r.headers["location"] == lands
        cookie = next(c for c in r.headers.get_list("set-cookie") if c.startswith(outside_web.COOKIE)).lower()
        assert all(x in cookie for x in ("path=/", "secure", "httponly", "samesite=lax")) and "max-age" not in cookie
        out.cookies.clear()


def test_the_page_keeps_its_code_and_makes_a_new_one(out, monkeypatch):
    code = code_on(out)
    assert code_on(out) == code
    r = out.get("/-/signin/wait?go=1", follow_redirects=False)
    assert r.headers["location"].startswith("/-/signin") and code_on(out) == code
    now = time.time()
    monkeypatch.setattr(outside.time, "time", lambda: now + outside.CODE_MINUTES * 60 + 2)
    assert out.get("/-/signin/wait").json()["to"].startswith("/-/signin") and code_on(out) != code


def test_nothing_out_there_leaves_a_trace_inside(out, tailnet):
    with auth.db() as c:
        before = list(c.iterdump())
    for _ in range(30):
        code_on(TestClient(outside_web.app, base_url=OUT))
    with auth.db() as c:
        assert list(c.iterdump()) == before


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
    sign_in(out, tailnet, VIEW)
    assert out.get("/files/A/report.pdf").status_code == 200
    assert 'data-rename="' not in out.get("/files/A").text
    r = out.post("/files/-/delete", data={"f": "A/report.pdf"}, headers={"Origin": OUT})
    assert r.status_code == 403 and (tmp / "Files/A/report.pdf").exists()


def test_taking_the_right_away_ends_the_session(out, tailnet):
    sign_in(out, tailnet, OP)
    assert out.get("/files/A", follow_redirects=False).status_code == 200
    r = tailnet.post("/admin/account/outside", data={"name": "op@example.com"}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and not auth.may_outside("op@example.com")
    assert out.get("/files/A", follow_redirects=False).status_code == 303 and outside.sessions() == []


# --- the tailnet side -------------------------------------------------------------------

def test_who_sees_the_form_for_a_code(tailnet, monkeypatch):
    assert "switched off" in tailnet.get("/signins", headers=OP).text
    monkeypatch.setattr(outside, "node", lambda: outside.Node(True, True, "Running", "files.example.ts.net", True))
    text = tailnet.get("/signins", headers=OP).text
    assert 'action="/signins/allow"' in text and "https://files.example.ts.net" in text
    no = {**as_("no@example.com"), "Origin": TAILNET}
    assert tailnet.get("/signins", headers=no).status_code == 403
    code = outside.code_of(outside.new_token())
    for headers in (no, {**OP, "Origin": "http://hut.example.ts.net"}, {**OP, "Origin": "https://evil.example"}):
        r = tailnet.post("/signins/allow", data={"code": code}, headers=headers, follow_redirects=False)
        assert r.status_code == 403 or "Not%20allowed" in r.headers["location"]
    with auth.db() as c:
        assert not c.execute("SELECT 1 FROM outside_codes").fetchone()


def test_admin_ticks_and_owner_ends_any_session(out, tailnet, env):
    _, calls = env
    page = tailnet.get("/admin", headers=OWNER).text
    assert page.count('action="/admin/account/outside"') == 4 and page.count(" checked ") == 3
    assert tailnet.post("/admin/account/outside", data={"name": "no@example.com", "on": "1"}, headers=OP).status_code == 403
    sign_in(out, tailnet, OP)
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


def test_an_address_of_ones_own_needs_no_tailscale(env, tailnet, monkeypatch, tmp_path):
    _, calls = env
    monkeypatch.setattr(outside, "TAILSCALED", tmp_path / "none")
    assert "HUTKEEPER_OUTSIDE_URL" in outside.switch(True)[1]
    for bad in ("http://files.example.com", "https://files.example.com/x", "files.example.com"):
        monkeypatch.setenv("HUTKEEPER_OUTSIDE_URL", bad)
        assert not outside.switch(True)[0]
    assert calls == []
    monkeypatch.setenv("HUTKEEPER_OUTSIDE_URL", "https://files.example.com/")
    tailnet.post("/outside/switch", data={"on": "1"}, headers=OWNER)
    assert calls[-2:] == [["systemctl", "--user", "disable", "--now", "hutkeeper-funnel.service"],
                          ["systemctl", "--user", "enable", "--now", "hutkeeper-outside.service"]]
    monkeypatch.setattr(projects, "run", lambda cmd, **kw: "enabled" if cmd[-1] == "hutkeeper-outside.service" else "")
    page = tailnet.get("/outside", headers=OWNER).text
    assert 'href="https://files.example.com"' in page and "Auth key" not in page and "The node runs" not in page
    assert "https://files.example.com" in tailnet.get("/signins", headers=OP).text
    assert "files.example.com" in tailnet.get("/admin", headers=OWNER).text
    tailnet.post("/outside/switch", data={"on": "0"}, headers=OWNER)
    assert calls[-1] == ["systemctl", "--user", "disable", "--now", *outside.UNITS]  # whatever ran before
