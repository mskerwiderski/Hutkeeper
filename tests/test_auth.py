import json

import pytest
from starlette.testclient import TestClient

from hutkeeper import auth, plugins, projects, web


@pytest.fixture
def users(tmp_path, monkeypatch):
    f = tmp_path / "users.json"
    monkeypatch.setenv("HUTKEEPER_USERS", str(f))
    return f


def test_owner_is_fixed(users):
    assert auth.role_of("owner@example.com") == "owner"
    assert auth.role_of(" Owner@Example.com ") == "owner"


def test_unknown_and_missing_login(users):
    assert auth.role_of(None) is None
    assert auth.role_of("") is None
    assert auth.role_of("anna@example.com") is None


def test_users_file_roles(users):
    users.write_text(json.dumps({"users": {"Anna@example.com": "view",
                                           "x@example.com": "admin"}}))
    assert auth.role_of("anna@example.com") == "view"
    assert auth.role_of("x@example.com") is None  # unknown role counts as none
    assert not auth.can_operate("view") and auth.can_operate("operate")


def test_broken_users_file(users):
    users.write_text("{not json")
    assert auth.role_of("anna@example.com") is None


@pytest.fixture
def client(tmp_path, monkeypatch, users):
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path))
    monkeypatch.setattr(projects, "all_projects", lambda: [])
    monkeypatch.setattr(plugins, "installed", lambda: [])
    return TestClient(web.app)


def test_page_needs_tailnet_login(client):
    r = client.get("/")
    assert r.status_code == 403 and "No tailnet user" in r.text


def test_page_refuses_unknown_login(client):
    r = client.get("/", headers={"Tailscale-User-Login": "stranger@example.com"})
    assert r.status_code == 403 and "stranger@example.com" in r.text


def test_page_for_owner(client):
    r = client.get("/", headers={"Tailscale-User-Login": "owner@example.com"})
    assert r.status_code == 200 and "Projects" in r.text


ORIGIN = {"Origin": "http://testserver"}
OWNER_H = {"Tailscale-User-Login": "owner@example.com", **ORIGIN}


def test_set_and_remove_user(users):
    assert auth.set_user(" Anna@Example.com ", "view")[0]
    assert auth.role_of("anna@example.com") == "view"
    assert auth.set_user("anna@example.com", "operate")[0]
    assert auth.role_of("anna@example.com") == "operate"
    assert not auth.set_user("owner@example.com", "view")[0]  # owner is fixed
    assert not auth.set_user("no-at-sign", "view")[0]
    assert not auth.set_user("a@b", "admin")[0]
    assert auth.remove_user("anna@example.com")[0]
    assert auth.role_of("anna@example.com") is None
    assert not auth.remove_user("anna@example.com")[0]


def test_admin_only_for_owner(client, users):
    auth.set_user("op@example.com", "operate")
    op = {"Tailscale-User-Login": "op@example.com", **ORIGIN}
    assert client.get("/admin", headers=op).status_code == 403
    r = client.post("/admin/set", data={"login": "x@example.com", "role": "operate"}, headers=op)
    assert r.status_code == 403 and auth.role_of("x@example.com") is None
    assert "Admin" not in client.get("/", headers=op).text.split("<main>")[0]


def test_owner_adds_login_from_admin_page(client, users):
    assert "Admin" in client.get("/", headers=OWNER_H).text.split("<main>")[0]
    r = client.post("/admin/set", data={"login": "x@example.com", "role": "view"},
                    headers=OWNER_H, follow_redirects=False)
    assert r.status_code == 303 and auth.role_of("x@example.com") == "view"
    assert "x@example.com" in client.get("/admin", headers=OWNER_H).text
    client.post("/admin/remove", data={"login": "x@example.com"}, headers=OWNER_H)
    assert auth.role_of("x@example.com") is None


# the iPhone web app has no Back: every page, errors too, has the navigation
OWNER = {"Tailscale-User-Login": "owner@example.com"}


def test_errors_are_pages_with_navigation(client, monkeypatch, users):
    r = client.get("/no/such/page", headers=OWNER)
    assert r.status_code == 404 and "tabbar-bottom" in r.text and 'href="/">Back to projects' in r.text
    r = client.get("/plugins/update", headers=OWNER)  # POST only
    assert r.status_code == 405 and "tabbar-bottom" in r.text
    r = client.get("/no/such/page")  # no access: no navigation either
    assert r.status_code == 404 and "tabbar-bottom" not in r.text
    users.write_text(json.dumps({"users": {"v@example.com": "view"}}))
    r = client.get("/new", headers={"Tailscale-User-Login": "v@example.com"})
    assert r.status_code == 403 and "Refused" in r.text and "tabbar-bottom" in r.text
    monkeypatch.setattr(projects, "all_projects", lambda: 1 / 0)
    r = TestClient(web.app, raise_server_exceptions=False).get("/", headers=OWNER)
    assert r.status_code == 500 and "Something went wrong" in r.text and "tabbar-bottom" in r.text
