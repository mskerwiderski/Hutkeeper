"""`hutkeeper` in the terminal: what must work when nobody can sign in.

Whoever has a shell as this Linux user owns Hutkeeper anyway, so nothing
here asks for a password.
"""

import argparse
import os
import sys
from pathlib import Path

from . import __version__, auth, config, doctor


def load_env() -> None:
    """The service's settings (config.env), unless set here already."""
    try:
        lines = (Path.home() / ".config/hutkeeper/config.env").read_text().splitlines()
    except OSError:
        return
    for line in lines:
        key, eq, value = line.strip().partition("=")
        if eq and key.startswith("HUTKEEPER_"):
            os.environ.setdefault(key, value.strip().strip("\"'"))


def _address() -> str:
    return config.url() or f"http://localhost:{config.port()}"


def _where() -> None:
    if not config.url():
        print("(or at the address you open Hutkeeper with - set HUTKEEPER_URL in ~/.config/hutkeeper/config.env)")


def setup_code() -> int:
    if not auth.needs_setup():
        print("Hutkeeper is set up already. Locked out? hutkeeper reset-access <name>", file=sys.stderr)
        return 1
    print(f"Open    {_address()}/setup\nCode    {auth.setup_code()}   (for {auth.LINK_HOURS} hours)")
    _where()
    return 0


def reset_access(name: str) -> int:
    bad, token = auth.reset_access(name)
    if bad:
        print(f"{bad} There are: {', '.join(a.name for a in auth.accounts()) or 'none'}", file=sys.stderr)
        return 1
    print(f"Passkeys, password and sessions of {name} are gone. A new way in, once, for {auth.LINK_HOURS} hours:\n"
          f"{_address()}/welcome/{token}")
    _where()
    return 0


def accounts() -> int:
    for a in auth.accounts():
        ways = ", ".join(([f"{a.passkeys} passkey(s)"] if a.passkeys else []) + (["password"] if a.password else []))
        print(f"{a.name:<30} {a.role:<8} {'blocked' if a.blocked else ways or 'not joined yet'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hutkeeper", description="Hutkeeper from the terminal.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="is everything there, and does the address work?")
    sub.add_parser("setup-code", help="the code for the setup page of a new Hutkeeper")
    sub.add_parser("accounts", help="who has an account")
    sub.add_parser("reset-access", help="a new one-time link for somebody locked out").add_argument("name")
    args = parser.parse_args(argv)
    load_env()
    if args.cmd == "reset-access":
        return reset_access(args.name)
    return {"doctor": doctor.run, "setup-code": setup_code, "accounts": accounts}[args.cmd]()


if __name__ == "__main__":
    sys.exit(main())
