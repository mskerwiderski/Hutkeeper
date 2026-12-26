"""The time zone Claude runs in on this machine.

hutkeeper-rc@ and hutkeeper-resume@ read
~/.config/hutkeeper/claude.env as EnvironmentFile - `TZ=<zone>`, or no TZ
line for the machine's own zone. Claude, its tools and git then see that zone. A
change takes effect when Remote Control for a project next starts: the file
is never removed, so its mtime tells which projects still run on the old zone.
"""

import os
import zoneinfo
from pathlib import Path

ETC_TIMEZONE = Path("/etc/timezone")
ETC_LOCALTIME = Path("/etc/localtime")


def env_file() -> Path:
    return Path(os.environ.get("HUTKEEPER_CLAUDE_ENV",
                               Path.home() / ".config/hutkeeper/claude.env"))


def machine_zone() -> str:
    """The machine's own zone, what Claude gets without a setting."""
    try:
        return ETC_TIMEZONE.read_text().strip() or "UTC"
    except OSError:
        pass
    try:
        return str(ETC_LOCALTIME.resolve()).split("zoneinfo/", 1)[1]
    except (OSError, IndexError):
        return "UTC"


def zones() -> list[str]:
    """Area/City zones (no Etc/, no legacy names like CET) plus UTC."""
    return ["UTC"] + sorted(z for z in zoneinfo.available_timezones()
                            if "/" in z and not z.startswith(("Etc/", "SystemV/", "US/")))


def zone() -> str | None:
    """The zone set for Claude, None = the machine's own."""
    try:
        for line in env_file().read_text().splitlines():
            if line.startswith("TZ="):
                return line[3:].strip() or None
    except OSError:
        pass
    return None


def set_zone(z: str) -> tuple[bool, str]:
    """'' = back to the machine's zone."""
    z = z.strip()
    if z and z not in zones():
        return False, f"Unknown time zone: {z}"
    f = env_file()
    if f.exists() and z == (zone() or ""):
        return True, f"Claude already starts in {z or machine_zone()}."   # no ● for nothing
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text("# Written by Hutkeeper (Admin): environment of the Claude sessions\n"
                   + (f"TZ={z}\n" if z else f"# no TZ: the machine's own zone ({machine_zone()})\n"))
    tmp.replace(f)
    return True, (f"Claude now starts in {z or machine_zone()}"
                  + ("" if z else " (the machine's own zone)")
                  + ". Projects marked ● pick it up when Remote Control restarts.")


def changed() -> float:
    """When the zone was last set - Remote Control started before runs on the old one."""
    try:
        return env_file().stat().st_mtime
    except OSError:
        return 0
