"""`hutkeeper doctor`: is everything there that Hutkeeper needs, and does the address work?

It looks with the PATH of the services, not of your shell: a Claude that only
the shell finds does not help a unit. It only looks, it changes nothing.
"""

import json
import os
import re
import shutil
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from getpass import getuser
from pathlib import Path

from . import auth, config, outside, projects

OK, BAD, NOTE = "ok", "!!", "--"   # --: works without, but worth knowing
WAY_IN = 'README, "The way in"'


@dataclass
class Check:
    state: str
    what: str
    fix: str = ""


def service_path() -> str:
    """As in systemd/*.service."""
    return f"{Path.home()}/.local/bin:/usr/local/bin:/usr/bin:/bin"


def _version(*cmd: str) -> str:
    m = re.search(r"\d+\.\d+[\w.]*", projects.act(list(cmd), timeout=20)[1])
    return m[0] if m else ""


def _program(name: str, package: str, why: str, state: str, flag: str) -> Check:
    if shutil.which(name):
        return Check(OK, f"{name} {_version(name, flag)}".strip())
    return Check(state, f"{name} not found - {why}", f"sudo apt install {package}")


def claude() -> Check:
    if not shutil.which("claude"):
        return Check(BAD, f"claude not found in {service_path()}",
                     "Install Claude Code: https://code.claude.com/docs/en/setup. Is it somewhere else? "
                     'mkdir -p ~/.local/bin && ln -s "$(command -v claude)" ~/.local/bin/claude')
    version = _version("claude", "--version")
    if "--remote-control" not in projects.act(["claude", "--help"], timeout=20)[1]:
        return Check(BAD, f"claude {version} has no Remote Control", "claude update")
    return Check(OK, f"claude {version}")


def claude_login() -> Check:
    s = projects.auth_status() if shutil.which("claude") else {}
    if not s.get("loggedIn"):
        return Check(BAD, "Claude is not signed in", "claude auth login - or later in Hutkeeper, under Admin")
    if s.get("authMethod", "claude.ai") != "claude.ai":
        return Check(BAD, f"Claude is signed in with {s['authMethod']}; Remote Control needs a claude.ai account",
                     "claude auth login")
    if not projects.first_start_done():
        return Check(BAD, "Claude still has its first questions - no session would come back after a restart",
                     "start claude once and answer them (leave with /exit) - or in Hutkeeper, under Admin")
    return Check(OK, "Claude is signed in")


def github() -> Check:
    without = "without it New project offers no GitHub repositories"
    if not shutil.which("gh"):
        return Check(NOTE, f"gh not found - {without}", "sudo apt install gh")
    if not projects.act(["gh", "auth", "status"], timeout=20)[0]:
        return Check(NOTE, f"gh is not signed in - {without}", "gh auth login")
    return Check(OK, f"gh {_version('gh', '--version')}, signed in")


def git_author() -> Check:
    if all(projects.act(["git", "config", "--global", k])[1].strip() for k in ("user.name", "user.email")):
        return Check(OK, "git knows who commits")
    return Check(NOTE, "git does not know who commits - Claude cannot commit",
                 'git config --global user.name "…" and git config --global user.email "…"')


def linger() -> Check:
    if projects.act(["loginctl", "show-user", getuser(), "-p", "Linger", "--value"])[1].strip() == "yes":
        return Check(OK, "keeps running when you are logged out")
    return Check(BAD, "everything stops when you log out", f"sudo loginctl enable-linger {getuser()}")


def probe(base: str) -> str:
    """'' if Hutkeeper answers at base and passkeys would work there, else what is wrong."""
    request = urllib.request.Request(f"{base}/signin/passkey/begin", data=b"{}", method="POST",
                                     headers={"Origin": base, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=8) as r:
            return "" if "get" in json.load(r) else "something else answers there"
    except urllib.error.HTTPError as e:
        body = e.read(4000).decode(errors="replace")
        if e.code == 403 and "Hutkeeper" in body:
            return "Hutkeeper answers, but the proxy does not pass on the Host header"
        if e.code == 400 and "Passkeys" in body:
            return "Hutkeeper answers, but passkeys need https:// and a host name"
        if e.code in (502, 503, 504):
            return "a proxy answers, but it does not reach Hutkeeper"
        return f"something else answers there ({e.code})"
    except urllib.error.URLError as e:
        return ("the certificate is not valid" if isinstance(e.reason, ssl.SSLError) else "nothing answers there"
                ) + f" ({e.reason})"
    except (OSError, ValueError, TypeError) as e:
        return f"something else answers there ({e})"


def probe_outside(url: str) -> str:
    """'' if the pages for outside answer at url. Not Hutkeeper itself: that has no such page."""
    if not outside.URL_RE.match(url):
        return "not an address like https://files.example.com"
    try:
        with urllib.request.urlopen(f"{url}/-/signin", timeout=8) as r:
            return "" if b"<h1>Hutkeeper Files</h1>" in r.read(200_000) else "something else answers there"
    except (OSError, ValueError) as e:
        return str(getattr(e, "reason", e))[:200]


def service() -> Check:
    base, log = f"http://localhost:{config.port()}", "journalctl --user -u hutkeeper -n 30"
    state = projects.act(["systemctl", "--user", "is-active", "hutkeeper.service"])[1].strip()
    if state != "active":
        return Check(BAD, f"hutkeeper.service is {state.splitlines()[0] if state else 'unknown'}", log)
    wrong = probe(base)
    if wrong:
        return Check(BAD, f"{base}: {wrong}", f"{log} - another port: HUTKEEPER_PORT in config.env")
    return Check(OK, f"Hutkeeper answers at {base}")


def address() -> Check:
    url = config.url()
    if not url:
        return Check(NOTE, "HUTKEEPER_URL is not set - you get in through an SSH tunnel only", WAY_IN)
    if not re.fullmatch(r"https?://[^/\s]+", url):
        return Check(BAD, f"HUTKEEPER_URL={url} is not an address like https://hut.example.com", WAY_IN)
    if url.startswith("http:") and not re.match(r"http://(localhost|127\.0\.0\.1)(:|$)", url):
        return Check(BAD, f"{url}: nobody can sign in without https://", WAY_IN)
    wrong = probe(url)
    return Check(BAD, f"{url}: {wrong}", WAY_IN) if wrong else Check(OK, f"{url} leads here, passkeys work there")


def accounts() -> Check:
    if auth.needs_setup():
        return Check(NOTE, "nobody has an account yet", "hutkeeper setup-code")
    return Check(OK, f"{len(auth.accounts())} account(s)")


def from_outside() -> Check | None:
    """Files from outside, if it is on: its process and its Tailscale node."""
    n, where = outside.node(), "Hutkeeper, Admin → Files from outside"
    if not n.on:
        return None
    if projects.act(["systemctl", "--user", "is-active", outside.UNITS[1]])[1].strip() != "active":
        return Check(BAD, f"Files from outside: {outside.UNITS[1]} does not run", f"journalctl --user -u {outside.UNITS[1]} -n 30")
    if own := config.outside_url():
        if projects.act(["systemctl", "--user", "is-active", outside.UNITS[0]])[1].strip() == "active":
            return Check(BAD, f"Files from outside: besides {own} its Tailscale node still runs",
                         f"systemctl --user disable --now {outside.UNITS[0]}")
        wrong = probe_outside(own)
        return (Check(BAD, f"Files from outside, {own}: {wrong}",
                      f"the reverse proxy has to lead to 127.0.0.1:{config.outside_port()}") if wrong else
                Check(OK, f"Files from outside at {own}"))
    if not n.running:
        return Check(BAD, "Files from outside: its Tailscale node does not run", "journalctl --user -u hutkeeper-funnel -n 30")
    if n.state != "Running" or not n.funnel:
        return Check(BAD, "Files from outside: its Tailscale node is not on the internet yet", where)
    return Check(OK, f"Files from outside at https://{n.name}")


CHECKS: tuple[Callable[[], Check | None], ...] = (
    claude, claude_login,
    lambda: _program("tmux", "tmux", "Remote Control runs in it", BAD, "-V"),
    lambda: _program("git", "git", "projects are git repositories", BAD, "--version"),
    git_author, github,
    lambda: _program("pdftoppm", "poppler-utils", "without it no preview of PDFs", NOTE, "-v"),
    linger, service, address, accounts, from_outside)


def run() -> int:
    os.environ["PATH"] = service_path()
    with ThreadPoolExecutor() as pool:
        found = [c for c in pool.map(lambda check: check(), CHECKS) if c]
    for c in found:
        print(f"{c.state}  {c.what}" + (f"\n      {c.fix}" if c.fix else ""))
    bad = sum(c.state == BAD for c in found)
    print(f"\n{bad} thing{'s' if bad > 1 else ''} to fix." if bad else "\nEverything it needs is there.")
    return 1 if bad else 0
