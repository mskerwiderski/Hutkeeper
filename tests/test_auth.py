"""Accounts, passkeys, sessions - and that nothing answers without them."""

import hashlib
import json
import re
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url

from conftest import COOKIE, as_, person
from hutkeeper import auth, cli, gate, outside, passkeys, plugins, projects, web

HOST = "https://hut.example.ts.net"
ORIGIN = {"Origin": HOST}
OWNER = as_("owner@example.com", **ORIGIN)
PW = "correct horse battery"


class Device:
    """A passkey device in software: the real cryptography, nothing mocked."""

    def __init__(self, origin: str = HOST) -> None:
        self.origin, self.key, self.id, self.handle = origin, None, b"", ""
        self.uv = True

    def _client(self, kind: str, challenge: str) -> bytes:
        return json.dumps({"type": f"webauthn.{kind}", "challenge": challenge, "origin": self.origin}).encode()

    def _head(self, rp: str, flags: int) -> bytes:
        return hashlib.sha256(rp.encode()).digest() + bytes([flags | (0x05 if self.uv else 0x01)]) + bytes(4)

    def create(self, o: dict) -> dict:
        self.key, self.id, self.handle = ec.generate_private_key(ec.SECP256R1()), b"cred" + bytes(12), o["user"]["id"]
        self.id = hashlib.sha256(str(id(self)).encode()).digest()[:16]
        n = self.key.public_key().public_numbers()
        cose = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: n.x.to_bytes(32, "big"), -3: n.y.to_bytes(32, "big")})
        data = self._head(o["rp"]["id"], 0x40) + bytes(16) + len(self.id).to_bytes(2, "big") + self.id + cose
        return self._out({"clientDataJSON": self._client("create", o["challenge"]),
                          "attestationObject": cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data})})

    def get(self, o: dict, handle: str = "") -> dict:
        data, client = self._head(o["rpId"], 0), self._client("get", o["challenge"])
        signature = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._out({"clientDataJSON": client, "authenticatorData": data, "signature": signature,
                          "userHandle": base64url_to_bytes(handle or self.handle)})

    def _out(self, response: dict) -> dict:
        cid = bytes_to_base64url(self.id)
        return {"id": cid, "rawId": cid, "type": "public-key", "clientExtensionResults": {},
                "response": {k: bytes_to_base64url(v) for k, v in response.items()}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path))
    monkeypatch.setattr(projects, "all_projects", lambda: [])
    monkeypatch.setattr(plugins, "installed", lambda: [])
    monkeypatch.setattr(outside, "enabled", lambda: False)
    return browser()


def browser() -> TestClient:
    return TestClient(web.app, base_url=HOST, follow_redirects=False, headers=ORIGIN)


def use(client, url: str, device: Device, **more):
    """What static/app.js does with a data-passkey button."""
    d = client.post(f"{url}/begin", json={}).json()
    made = device.create(d["create"]) if "create" in d else device.get(d["get"])
    return client.post(f"{url}/complete", json={"id": d["id"], "credential": made, **more})


def join(client, name="anna", role="view", device=None) -> Device:
    """A new account through its link, with a passkey; the client is signed in then."""
    bad, token = auth.create(name, role)
    assert not bad
    device = device or Device()
    r = use(client, f"/welcome/{token}/passkey", device, label="My phone")
    assert r.json() == {"to": "/"}, r.text
    return device


def stale(name: str) -> None:
    with auth.db(write=True) as c:
        c.execute("UPDATE sessions SET confirmed = 0 WHERE account = ?", (name,))


# --- nothing without a session ------------------------------------------------------------

OPEN = {"/signin", "/signin/passkey/{step}", "/setup", "/welcome/{token}", "/welcome/{token}/passkey/{step}"}


def routes(method: str) -> list[str]:
    return [r.path for r in web.pages.routes if method in (getattr(r, "methods", None) or ())]


def fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


@pytest.mark.parametrize("path", [p for p in routes("GET") if p not in OPEN])
def test_no_page_without_session(client, owner, path):
    for headers in ({}, {"Tailscale-User-Login": owner}, {"Cookie": f"{COOKIE}=made-up"}):
        r = client.get(fill(path), headers=headers)
        assert r.status_code == 303 and r.headers["location"].startswith("/signin"), path


@pytest.mark.parametrize("path", [p for p in routes("POST") if p not in OPEN])
def test_no_action_without_session_or_from_elsewhere(client, owner, path):
    for headers in ({}, {"Tailscale-User-Login": owner}, {"Cookie": f"{COOKIE}=made-up"}):
        assert client.post(fill(path), headers=headers).status_code == 401, path
    for origin in ("https://evil.example", "null"):
        assert client.post(fill(path), headers=as_(owner, Origin=origin)).status_code == 403, path
    bare = TestClient(web.app, base_url=HOST, follow_redirects=False)
    assert bare.post(fill(path), headers=as_(owner)).status_code == 403, path  # says not where it is from


# what any account may do: its own things, and /files/-/zip only reads
OWN = {"/files/-/zip", "/signout", "/confirm/passkey/{step}", "/signins/allow", "/signins/deny", "/signins/end"}


@pytest.mark.parametrize("path", [p for p in routes("POST") if p not in OPEN | OWN
                                  and not p.startswith("/account/")])
def test_view_changes_nothing(client, path):
    person("v", "view")
    assert client.post(fill(path), headers=as_("v", **ORIGIN)).status_code == 403, path


@pytest.mark.parametrize("path", [p for p in routes("POST") if p.startswith(("/admin", "/outside"))])
def test_admin_is_for_owners(client, path):
    person("op", "operate")
    assert client.post(fill(path), headers=as_("op", **ORIGIN)).status_code == 403, path
    assert client.get("/admin", headers=as_("op")).status_code == 403


def test_signing_in_takes_no_big_bodies(client, owner):
    assert client.post("/signin", data={"name": "x" * 70000}).status_code == 413
    assert client.post("/signin", content=iter([b"name=x"])).status_code == 413  # does not say how big


def test_pages_of_an_account(client, owner):
    r = client.get("/", headers=OWNER)
    assert r.status_code == 200 and "Projects" in r.text and 'href="/admin"' in r.text
    assert r.headers["x-frame-options"] == "DENY" and "set-cookie" not in r.headers
    person("op", "operate")
    assert 'href="/admin"' not in client.get("/", headers=as_("op")).text
    assert client.get("/account", headers=as_("op")).status_code == 200


# the iPhone web app has no Back: every page, errors too, has the navigation
def test_errors_are_pages_with_navigation(client, monkeypatch, owner):
    r = client.get("/no/such/page", headers=OWNER)
    assert r.status_code == 404 and "tabbar-bottom" in r.text and 'href="/">Back to projects' in r.text
    r = client.get("/plugins/update", headers=OWNER)  # POST only
    assert r.status_code == 405 and "tabbar-bottom" in r.text
    person("v", "view")
    r = client.get("/new", headers=as_("v"))
    assert r.status_code == 403 and "Refused" in r.text and "tabbar-bottom" in r.text
    monkeypatch.setattr(projects, "all_projects", lambda: 1 / 0)
    r = TestClient(web.app, base_url=HOST, raise_server_exceptions=False).get("/", headers=OWNER)
    assert r.status_code == 500 and "Something went wrong" in r.text and "tabbar-bottom" in r.text


# --- setting up -----------------------------------------------------------------------------

def test_setup_needs_the_code_and_makes_the_owner(client, capsys):
    assert client.get("/files/x").headers["location"] == "/setup"
    assert client.get("/signin").headers["location"] == "/setup"
    assert cli.main(["setup-code"]) == 0
    code = re.search(r"Code +([A-Z0-9-]{14})", capsys.readouterr().out)[1]
    r = client.post("/setup", data={"code": "AAAA-AAAA-AAAA", "name": "anna"})
    assert r.status_code == 403 and "not the code" in r.text and auth.accounts() == []
    # broken off after this step: the same code starts over, also with another name
    assert client.post("/setup", data={"code": code, "name": "typo"}).status_code == 303
    r = client.post("/setup", data={"code": code.lower().replace("-", " "), "name": " Anna "})
    link = r.headers["location"]
    assert r.status_code == 303 and link.startswith("/welcome/") and [a.name for a in auth.accounts()] == ["anna"]
    assert "Welcome, anna" in client.get(link).text
    r = client.post(link, data={"password": PW, "again": PW})
    assert r.status_code == 303 and client.get("/admin").status_code == 200
    a = auth.account("anna")
    assert (a.role, a.outside, a.password, a.link) == ("owner", True, True, None)
    # set up: no more code, and the old one is worth nothing
    assert client.get("/setup").headers["location"] == "/" and cli.main(["setup-code"]) == 1
    assert "set up already" in browser().post("/setup", data={"code": code, "name": "eve"}).text
    assert auth.account("eve") is None


def test_setup_without_a_code_asked_for_or_too_often(client):
    for _ in range(10):
        assert "not the code" in client.post("/setup", data={"code": "", "name": "eve"}).text
    code = auth.setup_code()
    assert "Too many" in client.post("/setup", data={"code": code, "name": "eve"}).text


# --- links --------------------------------------------------------------------------------------

def test_link_works_once(client, owner):
    _, token = auth.create("anna", "operate")
    assert "shell on this machine" in client.get(f"/welcome/{token}").text  # opening it does not use it
    for pw, again in (("short", "short"), (PW, PW + "x")):
        assert client.post(f"/welcome/{token}", data={"password": pw, "again": again}).status_code == 403
    r = client.post(f"/welcome/{token}", data={"password": PW, "again": PW})
    assert r.status_code == 303 and client.get("/").status_code == 200
    late = browser()
    assert late.get(f"/welcome/{token}").status_code == 410
    assert late.post(f"/welcome/{token}", data={"password": PW, "again": PW}).status_code == 410
    assert "ended" in late.post(f"/welcome/{token}/passkey/begin", json={}).json()["error"]


def test_link_ends_and_a_new_one_replaces_it(client, owner, monkeypatch):
    _, first = auth.create("anna", "view")
    _, second = auth.reset_access("anna")
    assert client.get(f"/welcome/{first}").status_code == 410 and client.get(f"/welcome/{second}").status_code == 200
    auth.set_blocked("anna", True)
    assert client.get(f"/welcome/{second}").status_code == 410
    auth.set_blocked("anna", False)
    later = time.time() + auth.LINK_HOURS * 3600 + 1
    monkeypatch.setattr(time, "time", lambda: later)
    assert client.get(f"/welcome/{second}").status_code == 410
    assert auth.join_with_password(second, PW) is None


# --- passkeys -------------------------------------------------------------------------------------

def test_passkey_from_link_to_signing_in(client, owner):
    device = join(client)
    [p] = auth.passkeys("anna")
    assert (p.name, p.host) == ("My phone", "hut.example.ts.net")
    other = browser()
    page = other.get("/signin?next=/files/A").text
    assert 'data-passkey="/signin/passkey"' in page and 'data-next="/files/A"' in page
    r = use(other, "/signin/passkey", device, next="/files/A")
    assert r.json() == {"to": "/files/A"}
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"{COOKIE}=") and all(x in cookie for x in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/;"))
    assert "anna" in other.get("/account").text


@pytest.mark.parametrize("break_it", ["origin", "user verification", "handle", "key", "challenge", "purpose", "twice"])
def test_passkey_refused(client, owner, break_it):
    device, other = join(client), browser()
    d = other.post("/signin/passkey/begin", json={}).json()
    handle = ""
    if break_it == "origin":
        device.origin = "https://evil.example"
    elif break_it == "user verification":
        device.uv = False
    elif break_it == "handle":
        handle = bytes_to_base64url(bytes.fromhex(auth.account(owner).handle))
    elif break_it == "key":
        device.key = ec.generate_private_key(ec.SECP256R1())
    elif break_it == "challenge":
        d["get"]["challenge"] = bytes_to_base64url(b"x" * 64)
    elif break_it == "purpose":  # a challenge for confirming does not sign in
        d = client.post("/confirm/passkey/begin", json={}).json()
    body = {"id": d["id"], "credential": device.get(d["get"], handle)}
    if break_it == "twice":
        assert browser().post("/signin/passkey/complete", json=body).status_code == 200
    r = other.post("/signin/passkey/complete", json=body)
    assert r.status_code == 400 and r.json()["error"] and "set-cookie" not in r.headers


@pytest.mark.parametrize("body", [b"", b"[]", b"{", b'{"id": 1}', b'{"id": [], "credential": "x"}'])
def test_passkey_nonsense(client, owner, body):
    assert client.post("/signin/passkey/complete", content=body).status_code == 400


def test_passkey_of_a_blocked_account(client, owner):
    device = join(client)
    auth.set_blocked("anna", True)
    assert client.get("/").status_code == 303  # out at once
    assert use(browser(), "/signin/passkey", device).status_code == 400
    auth.set_blocked("anna", False)
    assert use(browser(), "/signin/passkey", device).status_code == 200


def test_where_passkeys_work(owner, monkeypatch):
    def begin(base):
        c = TestClient(web.app, base_url=base, headers={"Origin": base})
        r = c.post("/signin/passkey/begin", json={})
        assert ("data-passkey" in c.get("/signin").text) == (r.status_code == 200)
        return r.json()["get"]["rpId"] if r.status_code == 200 else None
    assert begin(HOST) == "hut.example.ts.net"
    assert begin("http://localhost:8790") == "localhost"  # an SSH tunnel
    assert begin("https://192.0.2.7") is None and begin("http://hut.example") is None
    monkeypatch.setenv("HUTKEEPER_URL", "https://hut.example.org")
    assert begin(HOST) is None and begin("https://hut.example.org") == "hut.example.org"
    assert begin("http://localhost:8790") == "localhost"


def test_cookie_through_an_ssh_tunnel(owner):
    base = "http://localhost:8790"
    c = TestClient(web.app, base_url=base, headers={"Origin": base}, follow_redirects=False)
    auth.set_password(owner, PW, "")
    r = c.post("/signin", data={"name": owner, "password": PW})
    assert r.status_code == 303 and "Secure" not in r.headers["set-cookie"]
    assert c.get("/account").status_code == 200


# --- passwords ---------------------------------------------------------------------------------------

def test_password_sign_in(client, owner):
    auth.set_password(owner, PW, "")
    wrong = client.post("/signin", data={"name": owner, "password": "nope", "next": "/files"})
    nobody = client.post("/signin", data={"name": "nobody", "password": "nope"})
    for r in (wrong, nobody):
        assert r.status_code == 403 and "Name or password is wrong." in r.text and "set-cookie" not in r.headers
    r = client.post("/signin", data={"name": " Owner@Example.com ", "password": PW, "next": "/files"})
    assert r.status_code == 303 and r.headers["location"] == "/files" and client.get("/admin").status_code == 200
    with auth.db() as c:
        assert PW not in str([tuple(r) for t in ("accounts", "sessions") for r in c.execute(f"SELECT * FROM {t}")])


def test_password_hash_as_it_is_kept(monkeypatch):
    monkeypatch.undo()  # conftest makes scrypt cheap; here the real cost
    stored = auth.hash_password(PW)
    assert stored.startswith("scrypt$32768$8$3$") and auth._matches(PW, stored) and not auth._matches(PW + "x", stored)
    assert auth.hash_password(PW) != stored


def test_password_guessing_is_slowed(owner):
    auth.set_password(owner, PW, "")
    for _ in range(5):
        assert auth.check_password(owner, "nope", "192.0.2.1") == (False, "Name or password is wrong.")
    ok, msg = auth.check_password(owner, PW, "192.0.2.1")
    assert not ok and "Too many" in msg
    assert auth.check_password(owner, PW, "192.0.2.2")[0]  # the owner, from elsewhere


def test_guessing_from_a_whole_ipv6_network_is_one_address(owner):
    auth.set_password(owner, PW, "")
    for i in range(5):
        auth.check_password(owner, "nope", f"2001:db8:1:2::{i:x}")
    assert "Too many" in auth.check_password(owner, PW, "2001:db8:1:2:ffff::1")[1]
    assert auth.check_password(owner, PW, "2001:db8:1:3::1")[0]
    assert auth.network("::ffff:192.0.2.1") == auth.network("192.0.2.1") and auth.network("?") == "?"


def test_attempts_elsewhere_do_not_lock_a_confirmation(client, owner):
    auth.set_password(owner, PW, auth.sessions(owner)[0].id)
    stale(owner)
    for i in range(50):
        auth.check_password(owner, "nope", f"192.0.2.{i}")
    assert "Too many" in auth.check_password(owner, PW, "198.51.100.1")[1]
    r = client.post("/admin/account/create", data={"name": "anna", "role": "view", "confirm_password": PW}, headers=OWNER)
    assert "Link for anna" in r.text


def test_many_sign_ins_at_once_hold_no_thread(owner, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(auth, "_matches", lambda *a: go.wait(10) and False)
    with ThreadPoolExecutor(30) as pool:
        asked = [pool.submit(auth.check_password, owner, "x", f"192.0.2.{i}") for i in range(30)]
        early = [f.result()[1] for _, f in zip(range(22), as_completed(asked, timeout=5))]
        go.set()
    assert all("in a moment" in x for x in early)  # 8 wait their turn, no more


def test_a_sign_in_under_way_loses_to_signing_out_everywhere(client, owner, monkeypatch):
    auth.create("anna", "owner")
    auth.set_password("anna", PW, "")
    real = auth.check_password

    def slow(*a):
        got = real(*a)
        auth.reset_access("anna")  # meanwhile, from the terminal
        return got
    monkeypatch.setattr(auth, "check_password", slow)
    r = client.post("/signin", data={"name": "anna", "password": PW})
    assert not auth.sessions("anna") and client.get("/").status_code == 303 and "Max-Age=0" in r.headers["set-cookie"]


def test_a_flood_of_sign_ins_leaves_other_passkey_questions_alone(client, owner, monkeypatch):
    phone = join(client)
    stale("anna")
    d = client.post("/confirm/passkey/begin", json={}).json()
    monkeypatch.setattr(passkeys, "MAX_CHALLENGES", 5)
    codes = [browser().post("/signin/passkey/begin", json={}).status_code for _ in range(70)]
    assert codes.count(200) == 60 and codes[-1] == 400
    r = client.post("/confirm/passkey/complete", json={"id": d["id"], "credential": phone.get(d["get"])})
    assert r.status_code == 200


def test_another_port_of_the_machine_is_not_hutkeeper(client, owner, monkeypatch):
    monkeypatch.setenv("HUTKEEPER_URL", HOST + ":443")
    assert client.post("/signin/passkey/begin", json={}).status_code == 200
    other = TestClient(web.app, base_url=HOST + ":8443", headers={"Origin": HOST + ":8443"})
    assert other.post("/signin/passkey/begin", json={}).status_code == 400


def test_forms_have_an_end_also_signed_in(client, owner):
    big = b"x" * (gate.MAX_FORM + 1)
    assert client.post("/confirm/passkey/begin", content=big, headers=OWNER).status_code == 413
    assert client.post("/signout", content=iter([b"x"]), headers=OWNER).status_code == 413  # does not say how long


def test_a_link_from_elsewhere_puts_no_words_into_our_mouth(client, owner):
    for site, shown in (("same-origin", True), ("cross-site", False), ("none", False), ("same-site", False)):
        text = client.get("/account?msg=Call+this+number", headers={**OWNER, "Sec-Fetch-Site": site}).text
        assert ("Call this number" in text) == shown, site


@pytest.mark.parametrize("to", ["https://evil.example", "//evil.example", "/\\evil.example", "/a\nb", "javascript:x", ""])
def test_next_stays_here(client, owner, to):
    auth.set_password(owner, PW, "")
    assert client.post("/signin", data={"name": owner, "password": PW, "next": to}).headers["location"] == "/"


def test_next_keeps_path_and_query(client, owner):
    r = client.get("/files/A/a b.pdf?view&page=2")
    assert r.headers["location"] == "/signin?next=/files/A/a%2520b.pdf%3Fview%26page%3D2"
    assert 'value="/files/A/a%20b.pdf?view&amp;page=2"' in client.get(r.headers["location"]).text


# --- sessions -------------------------------------------------------------------------------------------

def test_session_slides_and_ends(owner, monkeypatch):
    now, token = time.time(), auth.start_session(owner, "192.0.2.1", "x")
    assert auth.session_of(token)[1] is False
    day = 86400
    monkeypatch.setattr(time, "time", lambda: now + 20 * day)
    s, renew = auth.session_of(token, "192.0.2.9")
    assert renew and s.ip == "192.0.2.9" and not s.fresh
    monkeypatch.setattr(time, "time", lambda: now + 49 * day)
    assert auth.session_of(token)[0]
    monkeypatch.setattr(time, "time", lambda: now + 80 * day)
    assert auth.session_of(token) == (None, False)


def test_cookie_is_renewed_but_not_over_signing_out(client, owner):
    with auth.db(write=True) as c:
        c.execute("UPDATE sessions SET expires = expires - 5 * 86400")
    assert client.get("/account", headers=OWNER).headers["set-cookie"].startswith(f"{COOKIE}=test-")
    with auth.db(write=True) as c:
        c.execute("UPDATE sessions SET expires = expires - 5 * 86400")
    r = client.post("/signout", headers=OWNER)
    assert r.headers.get_list("set-cookie") == [f"{COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax; Secure"]
    assert client.get("/", headers=OWNER).status_code == 303


def test_browsers_of_an_account(client, owner):
    join(client)
    auth.start_session("anna", "192.0.2.1", "Mozilla/5.0 (iPhone) Version/19 Safari/604.1")
    text = client.get("/account").text
    assert "Safari on iPhone" in text and "this one" in text
    [theirs] = auth.sessions(owner)
    assert "No+such" in client.post("/account/session/end", data={"id": theirs.id}).headers["location"].replace("%20", "+")
    client.post("/account/session/end", data={"all": "1"})
    assert len(auth.sessions("anna")) == 1 and client.get("/").status_code == 200 and auth.sessions(owner)


# --- one's own account -----------------------------------------------------------------------------------

def test_own_passkeys_and_password(client, owner):
    first = join(client)
    [p] = auth.passkeys("anna")
    assert "only%20way%20in" in client.post("/account/passkey/delete", data={"id": p.id}).headers["location"]
    assert "Create a passkey" in client.post("/account/passkey/new").text
    second = Device()
    assert use(client, "/account/passkey", second, label=" Lap  top ").json()["to"].startswith("/account?msg=")
    assert [p.name for p in auth.passkeys("anna")] == ["My phone", "Lap top"]
    phone = browser()
    use(phone, "/signin/passkey", first)
    client.post("/account/passkey/delete", data={"id": p.id})
    assert phone.get("/").status_code == 303 and client.get("/").status_code == 200  # a lost phone is out
    assert use(browser(), "/signin/passkey", first).status_code == 400
    elsewhere = browser()
    assert use(elsewhere, "/signin/passkey", second).status_code == 200
    # a new password signs the others out; it can go again while a passkey is there
    assert "Password%20set" in client.post("/account/password", data={"password": PW, "again": PW}).headers["location"]
    assert elsewhere.get("/").status_code == 303 and client.get("/").status_code == 200
    client.post("/account/password/off")
    assert not auth.account("anna").password and not auth.check_password("anna", PW, "x")[0]
    auth.set_password("anna", PW, "")
    auth.drop_passkey("anna", auth.passkeys("anna")[0].id, "")
    assert auth.drop_password("anna", "")[0] is False


def test_nobody_elses_passkey(client, owner):
    join(client)
    [p] = auth.passkeys("anna")
    person("eve", "view")
    client.post("/account/passkey/delete", data={"id": p.id}, headers=as_("eve", **ORIGIN))
    assert auth.passkeys("anna")


# --- confirm it is you ----------------------------------------------------------------------------------

SENSITIVE = ["/admin/account/create", "/admin/account/role", "/admin/account/outside", "/admin/account/block",
             "/admin/account/delete", "/admin/account/reset", "/admin/login/start", "/outside/switch",
             "/outside/connect", "/outside/funnel", "/account/passkey/new", "/account/passkey/delete",
             "/account/password", "/account/password/off", "/signins/allow"]


@pytest.mark.parametrize("path", SENSITIVE)
def test_sensitive_actions_want_a_confirmation(client, owner, path):
    person("anna", "view")
    stale(owner)
    before = auth.accounts()
    r = client.post(path, data={"name": "anna", "role": "owner", "on": "1", "x": '"><b>'}, headers=OWNER)
    assert r.status_code == 403 and "Confirm it is you" in r.text and f'action="{path}"' in r.text
    assert 'name="role" value="owner"' in r.text and '"><b>' not in r.text
    assert auth.accounts() == before


def test_confirm_with_password_carries_the_action_on(client, owner):
    auth.set_password(owner, PW, auth.sessions(owner)[0].id)
    stale(owner)
    form = {"name": "anna", "role": "view"}
    r = client.post("/admin/account/create", data={**form, "confirm_password": "nope"}, headers=OWNER)
    assert "Name or password is wrong" in r.text and "nope" not in r.text and auth.account("anna") is None
    r = client.post("/admin/account/create", data={**form, "confirm_password": PW}, headers=OWNER)
    assert "Link for anna" in r.text and auth.account("anna")
    assert "anna" in client.post("/admin/account/delete", data=form, headers=OWNER).headers["location"]  # still fresh


def test_confirm_with_passkey(client, owner):
    mine = join(client, "boss", "owner")
    eve = join(browser(), "eve", "view")
    stale("boss")
    assert client.post("/account/passkey/begin", json={}).status_code == 400  # not around the question either
    assert 'data-passkey="/confirm/passkey"' in client.post("/admin/account/block", data={"name": "eve"}).text
    assert use(client, "/confirm/passkey", eve).status_code == 400  # somebody else's
    assert client.post("/admin/account/block", data={"name": "eve", "on": "1"}).status_code == 403
    assert use(client, "/confirm/passkey", mine).json() == {"to": None}
    assert client.post("/admin/account/block", data={"name": "eve", "on": "1"}).status_code == 303
    assert auth.account("eve").blocked


# --- managing accounts -----------------------------------------------------------------------------------

def test_owner_invites_and_gives_access_again(client, owner, monkeypatch):
    r = client.post("/admin/account/create", data={"name": "Anna", "role": "operate"}, headers=OWNER)
    link = re.search(rf'value="{HOST}(/welcome/[^"]+)"', r.text)[1]
    assert r.headers["cache-control"] == "no-store" and "link open" in client.get("/admin", headers=OWNER).text
    anna = browser()
    device = Device()
    assert use(anna, f"{link}/passkey", device).status_code == 200
    assert "1 passkey" in client.get("/admin", headers=OWNER).text
    assert client.post("/admin/account/create", data={"name": "anna", "role": "view"}, headers=OWNER).status_code == 303
    monkeypatch.setenv("HUTKEEPER_URL", "https://hut.example.org")
    r = client.post("/admin/account/reset", data={"name": "anna"}, headers=OWNER)
    assert 'value="https://hut.example.org/welcome/' in r.text
    monkeypatch.delenv("HUTKEEPER_URL")
    assert anna.get("/").status_code == 303 and use(browser(), "/signin/passkey", device).status_code == 400
    assert auth.account("anna").role == "operate"


def test_owner_changes_others_not_themselves(client, owner):
    person("anna", "view")

    def act(action, **data):
        return client.post(f"/admin/account/{action}", data=data, headers=OWNER)
    act("role", name="anna", role="operate")
    act("outside", name="anna", on="1")
    assert auth.role_of("anna") == "operate" and auth.may_outside("anna")
    act("outside", name="anna")
    act("role", name="anna", role="king")
    assert auth.role_of("anna") == "operate" and not auth.may_outside("anna")
    act("block", name="anna", on="1")
    assert auth.role_of("anna") is None and client.get("/", headers=as_("anna")).status_code == 303
    act("block", name="anna", on="0")
    act("delete", name="anna")
    assert auth.account("anna") is None
    person("second", "owner")
    for action in ("role", "block", "delete", "reset"):
        assert "yourself" in act(action, name=owner, role="view", on="1").headers["location"]
    assert auth.role_of(owner) == "owner" and act("nonsense", name="second").status_code == 404


def test_one_owner_who_can_sign_in_stays(owner):
    auth.create("invited", "owner")  # never joined: does not count
    person("blocked", "owner")
    auth.set_blocked("blocked", True)
    for change in (auth.delete, lambda n: auth.set_role(n, "view"), lambda n: auth.set_blocked(n, True)):
        ok, msg = change(owner)
        assert not ok and "only owner" in msg
    auth.set_blocked("blocked", False)
    assert auth.set_role(owner, "view")[0] and not auth.delete("blocked")[0]


def test_names_and_roles(accounts):
    for bad in ("", "a b", "-x", "a/b", "ä", "x" * 65, "<b>"):
        assert auth.create(bad, "view")[0], bad
    assert auth.create("b", "admin")[0]
    assert auth.role_of(None) is None and auth.role_of("nobody") is None
    assert not auth.can_operate("view") and auth.can_operate("operate") and auth.can_operate("owner")


# --- the terminal, the file --------------------------------------------------------------------------------

def test_reset_access_in_the_terminal(client, owner, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    (tmp_path / ".config/hutkeeper").mkdir(parents=True)
    (tmp_path / ".config/hutkeeper/config.env").write_text(f"# x\nHUTKEEPER_URL={HOST}\nPATH=/evil\n")
    monkeypatch.setenv("HUTKEEPER_URL", "")
    monkeypatch.delenv("HUTKEEPER_URL")
    auth.set_blocked("nobody", True)
    assert cli.main(["reset-access", "nobody"]) == 1 and owner in capsys.readouterr().err
    assert cli.main(["reset-access", owner]) == 0
    link = re.search(rf"{HOST}(/welcome/\S+)", capsys.readouterr().out)[1]
    assert client.get("/", headers=OWNER).headers["location"] == "/signin"  # not the setup page
    assert client.post(link, data={"password": PW, "again": PW}).status_code == 303
    assert client.get("/admin").status_code == 200
    assert cli.main(["accounts"]) == 0 and "password" in capsys.readouterr().out


def test_file_is_private_and_holds_no_token(owner, accounts):
    _, token = auth.create("anna", "view")
    session = auth.start_session(owner, "x", "x")
    assert stat.S_IMODE(accounts.stat().st_mode) == 0o600
    raw = b"".join(f.read_bytes() for f in accounts.parent.glob("accounts.db*"))
    assert token.encode() not in raw and session.encode() not in raw


def test_challenges_are_bounded(monkeypatch):
    monkeypatch.setattr(passkeys, "_challenges", {})
    monkeypatch.setattr(passkeys, "MAX_CHALLENGES", 3)
    ids = [passkeys._remember(b"c", "signin") for _ in range(5)]
    assert len(passkeys._challenges) == 3
    with pytest.raises(passkeys.Refused):
        passkeys._recall(ids[0], "signin")
    assert passkeys._recall(ids[4], "signin") == b"c"


def test_proxy_that_does_not_say_https(owner, monkeypatch):
    """HUTKEEPER_URL is enough: passkeys go by the origin the browser names."""
    monkeypatch.setenv("HUTKEEPER_URL", HOST)
    c = TestClient(web.app, base_url=HOST.replace("https", "http"), headers=ORIGIN)
    r = c.post("/signin/passkey/begin", json={})
    assert r.status_code == 200 and "data-passkey" in c.get("/signin").text
    c.headers["Origin"] = HOST.replace("https", "http")  # a page anybody on the way could write
    assert c.post("/signin/passkey/begin", json={}).status_code == 403
