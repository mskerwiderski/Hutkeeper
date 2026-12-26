"""Claude Code plugins on this machine: installed vs. newest version, and updating.

Installed: `claude plugin list --json`. Newest: the marketplace's own copy
under ~/.claude/plugins/marketplaces/<name>/.claude-plugin/marketplace.json,
as current as the last `claude plugin marketplace update`.

A Remote Control service loads plugins when it starts, so after an update
every service that started before it needs a restart. Services with running
sessions are left alone - a restart would end those sessions.
"""

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import claudeenv, projects


@dataclass
class Plugin:
    id: str                 # name@marketplace
    name: str
    marketplace: str
    version: str
    latest: str             # "" = not found in the marketplace
    enabled: bool
    updated: datetime | None
    description: str = ""   # one line, "" = the plugin has none

    @property
    def outdated(self) -> bool:
        return bool(self.latest) and isinstance(self.latest, str) and version_key(self.latest) > version_key(self.version)


@dataclass
class Marketplace:
    name: str
    repo: str
    updated: datetime | None


def version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in v.split("."))


def _date(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None
    except ValueError:
        return None


def plugins_dir() -> Path:
    return Path.home() / ".claude/plugins"


def marketplaces() -> list[Marketplace]:
    try:
        data = json.loads((plugins_dir() / "known_marketplaces.json").read_text())
    except (OSError, ValueError):
        return []
    return [Marketplace(name=k, repo=v.get("source", {}).get("repo", ""),
                        updated=_date(v.get("lastUpdated")))
            for k, v in sorted(data.items())]


def latest_versions() -> dict[str, str]:
    """{'name@marketplace': version} from the local marketplace copies."""
    out = {}
    for f in (plugins_dir() / "marketplaces").glob("*/.claude-plugin/marketplace.json"):
        mp = f.parent.parent.name
        try:
            for p in json.loads(f.read_text()).get("plugins", []):
                if p.get("name") and p.get("version"):
                    out[f"{p['name']}@{mp}"] = p["version"]
        except (OSError, ValueError):
            continue
    return out


def description(p: dict) -> str:
    """What a plugin is for, in one line. `p` = its entry in `claude plugin list`:
    built-in ones carry a summary there, all others say it in their own manifest."""
    text = p.get("summary")
    if not text and p.get("installPath"):
        try:
            text = json.loads((Path(p["installPath"]) / ".claude-plugin/plugin.json").read_text()).get("description")
        except (OSError, ValueError, AttributeError):
            pass
    return " ".join(text.split()) if isinstance(text, str) else ""


def installed() -> list[Plugin]:
    try:
        data = json.loads(projects.run(["claude", "plugin", "list", "--json"], timeout=60))
    except ValueError:
        return []
    latest = latest_versions()
    out = []
    for p in data if isinstance(data, list) else []:
        pid = p.get("id", "")
        name, _, mp = pid.partition("@")
        out.append(Plugin(id=pid, name=name, marketplace=mp, version=p.get("version", ""),
                          latest=latest.get(pid, ""), enabled=bool(p.get("enabled")),
                          updated=_date(p.get("lastUpdated")), description=description(p)))
    return sorted(out, key=lambda p: p.id)


def last_plugin_change(plugins: list[Plugin]) -> float:
    return max((p.updated.timestamp() for p in plugins if p.updated), default=0)


def restart_since() -> float:
    """Last change Remote Control loads only when it starts: plugins, Claude's time zone."""
    return max(last_plugin_change(installed()), claudeenv.changed())


def needs_restart(remote: projects.Remote, changed: float) -> bool:
    """Running since before restart_since() - still on old plugins or the old zone."""
    return remote.active and 0 < remote.started < changed


def refresh() -> tuple[bool, str]:
    """Fetch the marketplaces, so 'latest' is current."""
    return projects.act(["claude", "plugin", "marketplace", "update"], timeout=180)


def update_all() -> list[str]:
    """Fetch, update every outdated plugin, restart Remote Control where no
    session is at work (idle ones come back resumed).
    Returns one line per step for the page."""
    log = []
    ok, out = refresh()
    log.append("Marketplaces fetched." if ok else f"Fetching the marketplaces failed: {out}")
    for p in installed():
        if p.outdated:
            ok, out = projects.act(["claude", "plugin", "update", p.id], timeout=180)
            log.append(f"{p.id}: {p.version} → {p.latest}" if ok else f"{p.id} failed: {out}")
    changed = restart_since()
    for name in projects.project_names():
        r = projects.remote_state(name)
        if not needs_restart(r, changed):
            continue
        busy = [x for x in projects.sessions(name) if not x.resumed and x.status != "idle"]
        if busy:
            log.append(f"{name}: restart pending - {len(busy)} session(s) at work.")
        else:
            ok, out = projects.remote_action(name, "restart")
            log.append(f"{name}: restarted. {out}".strip() if ok else f"{name}: restart failed: {out}")
    return log
