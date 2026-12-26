import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from conftest import person
from hutkeeper import cli, config, doctor, outside, projects


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """A machine where everything is there; a test takes something away."""
    said = {"claude --version": "2.1.0 (Claude Code)", "claude --help": "  --remote-control [name]", "tmux -V": "tmux 3.5a",
            "git --version": "git version 2.47.3", "gh --version": "gh version 2.46.0", "gh auth": "ok",
            "git config": "x", "pdftoppm -v": "pdftoppm version 25.03.0", "loginctl show-user": "yes",
            "systemctl --user": "active\n"}
    has = {"claude", "tmux", "git", "gh", "pdftoppm"}
    login = {"loggedIn": True, "authMethod": "claude.ai"}
    monkeypatch.setattr(doctor.shutil, "which", lambda name: name if name in has else None)
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (True, said.get(" ".join(cmd[:2]), "")))
    monkeypatch.setattr(projects, "auth_status", lambda: login)
    monkeypatch.setattr(projects, "first_start_done", lambda: True)
    monkeypatch.setattr(doctor, "probe", lambda base: "")
    monkeypatch.setattr(outside, "node", lambda: outside.Node(False, False, "", "", False))
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", "/x")
    monkeypatch.setenv("HUTKEEPER_URL", "https://hut.example.org")
    return said, has, login


def test_all_there(machine, capsys):
    person("anna", "owner")
    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "!!" not in out and "--  " not in out and "claude 2.1.0" in out and "tmux 3.5a" in out


@pytest.mark.parametrize("name, needed", [("claude", True), ("tmux", True), ("git", True), ("gh", False), ("pdftoppm", False)])
def test_a_program_is_missing(machine, capsys, name, needed):
    machine[1].discard(name)
    assert cli.main(["doctor"]) == int(needed)
    assert f"{'!!' if needed else '--'}  {name} not found" in capsys.readouterr().out


def test_what_else_can_be_wrong(machine, capsys):
    said, _, login = machine
    said |= {"claude --help": "", "loginctl show-user": "no", "systemctl --user": "failed\n", "git config": ""}
    login["authMethod"] = "api_key"
    assert cli.main(["doctor"]) == 1
    out = capsys.readouterr().out
    for text in ("no Remote Control", "enable-linger", "hutkeeper.service is failed", "who commits", "api_key",
                 "hutkeeper setup-code", "4 things to fix"):
        assert text in out, text


def test_claude_never_started_in_a_terminal(machine, monkeypatch, capsys):
    person("anna", "owner")
    monkeypatch.setattr(projects, "first_start_done", lambda: False)
    assert cli.main(["doctor"]) == 1
    assert "first questions" in capsys.readouterr().out


def test_files_from_outside(machine, monkeypatch):
    assert doctor.from_outside() is None  # off: nothing to say
    for node, state in (((True, False, "", "", False), doctor.BAD), ((True, True, "NeedsLogin", "", False), doctor.BAD),
                        ((True, True, "Running", "files.example.ts.net", False), doctor.BAD),
                        ((True, True, "Running", "files.example.ts.net", True), doctor.OK)):
        monkeypatch.setattr(outside, "node", lambda n=node: outside.Node(*n))
        assert doctor.from_outside().state == state, node
    machine[0]["systemctl --user"] = "failed\n"
    assert doctor.from_outside().state == doctor.BAD


def test_address(machine, monkeypatch):
    assert doctor.address().state == doctor.OK
    monkeypatch.setenv("HUTKEEPER_URL", "hut.example.org")
    assert doctor.address().state == doctor.BAD
    monkeypatch.setenv("HUTKEEPER_URL", "http://hut.example.org")
    assert "https" in doctor.address().what and doctor.address().state == doctor.BAD
    monkeypatch.setenv("HUTKEEPER_URL", "")
    assert doctor.address().state == doctor.NOTE
    monkeypatch.setenv("HUTKEEPER_PORT", "9000")
    assert config.port() == 9000 and "http://localhost:9000" in doctor.service().what


@pytest.mark.parametrize("status, body, says", [
    (200, json.dumps({"id": "x", "get": {}}), ""), (200, "[]", "something else"), (200, "<html>", "something else"),
    (403, "a Hutkeeper page", "Host header"), (400, '{"error": "Passkeys do not"}', "https://"),
    (502, "", "does not reach"), (404, "nginx", "something else answers there (404)")])
def test_probe(status, body, says):
    class Answer(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            assert self.path == "/signin/passkey/begin" and self.headers["Origin"].endswith(self.headers["Host"])
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=server.handle_request, daemon=True).start()
    wrong = doctor.probe(f"http://127.0.0.1:{server.server_port}")
    server.server_close()
    assert (wrong == "") if not says else says in wrong


def test_probe_nothing_there():
    assert "nothing answers" in doctor.probe("http://127.0.0.1:9")


def test_files_from_outside_at_an_address_of_ones_own(machine, monkeypatch):
    said = machine[0]
    monkeypatch.setenv("HUTKEEPER_OUTSIDE_URL", "https://files.example.com")
    monkeypatch.setattr(outside, "node", lambda: outside.Node(True, True, "Running", "files.example.com", True))
    states = {outside.UNITS[0]: "inactive", outside.UNITS[1]: "active"}
    monkeypatch.setattr(projects, "act", lambda cmd, **kw: (True, states.get(cmd[-1], said.get(" ".join(cmd[:2]), ""))))
    monkeypatch.setattr(doctor, "probe_outside", lambda url: "")
    assert doctor.from_outside().state == doctor.OK
    monkeypatch.setattr(doctor, "probe_outside", lambda url: "something else answers there")
    assert "8791" in doctor.from_outside().fix
    states[outside.UNITS[0]] = "active"
    assert "still runs" in doctor.from_outside().what
