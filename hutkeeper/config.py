"""Settings, all from the environment - the service reads them from
~/.config/hutkeeper/config.env (see config.env.example). Everything has a
default, so an empty file works.
"""

import os
import socket
from pathlib import Path


def name() -> str:
    """What the pages call this machine; its host name unless set."""
    return os.environ.get("HUTKEEPER_NAME", "").strip() or socket.gethostname().split(".")[0]


def url() -> str:
    """The address people open, https://…"""
    return os.environ.get("HUTKEEPER_URL", "").strip().rstrip("/")


def _port(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value.isdigit() else default


def port() -> int:
    """Where Hutkeeper listens, on 127.0.0.1 only (hutkeeper.service)."""
    return _port("HUTKEEPER_PORT", 8790)


def outside_port() -> int:
    """... and the process for Files from outside (hutkeeper-outside.service)."""
    return _port("HUTKEEPER_OUTSIDE_PORT", 8791)


def status_file() -> Path:
    """What needs attention, for a monitoring of your own (projects.write_health)."""
    return Path(os.environ.get("HUTKEEPER_STATUS_FILE") or
                Path.home() / ".local/state/hutkeeper/status.json").expanduser()


def outside_host() -> str:
    """Host name of the Tailscale node for Files from outside."""
    return os.environ.get("HUTKEEPER_OUTSIDE_HOST", "").strip() or "hutkeeper-files"


def outside_url() -> str:
    """Files from outside behind a reverse proxy of your own instead of that node: its
    address, https://files.example.com. "" = the Tailscale node."""
    return os.environ.get("HUTKEEPER_OUTSIDE_URL", "").strip().rstrip("/")
