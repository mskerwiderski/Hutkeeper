"""The Claude sessions a project keeps on this machine, to look at and delete.

Claude stores each session of a folder in ~/.claude/projects/<folder>/
(projects.transcript_dir): <id>.jsonl, the transcript `claude --resume`
continues from, and <id>/ for its subagents and large tool results. They stay
when the session is archived or deleted in the app; Claude itself removes
them after 30 days (cleanupPeriodDays). Deleting one here moves both to
~/.claude/projects/.trash/<folder>/<time>/; only "Empty trash" removes
for good. A running session (projects.live_ids) is never touched, nor is
anything else in the folder - memory/ above all.
"""

import json
import re
import shutil
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import projects

TRASH = ".trash"
STAMP_RE = re.compile(r"^\d{8}-\d{6}(?:\.\d+)?\Z")  # a trash folder: <time>, <time>.<n>


def folder(name: str) -> Path:
    return projects.transcript_dir(projects.root() / name)


def trash_root() -> Path:
    return Path.home() / ".claude/projects" / TRASH


def trash_dir(name: str) -> Path:
    return trash_root() / folder(name).name


@dataclass
class Stored:
    id: str
    title: str      # its title in the app if Claude kept one, else what was said first
    size: int
    modified: datetime
    running: bool


def _size(p: Path) -> int:
    if p.is_symlink() or not p.exists():
        return 0
    if p.is_file():
        return p.stat().st_size
    return sum(f.lstat().st_size for f in p.rglob("*") if f.is_file() and not f.is_symlink())


def title(f: Path) -> str:
    """A custom title wins (it may come late); else the first thing said."""
    custom = first = ""
    try:
        with f.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"custom-title"' in line or (not first and '"user"' in line):
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("type") == "custom-title":
                        custom = str(d.get("customTitle") or custom)
                    elif not first and d.get("type") == "user" and not d.get("isMeta"):
                        text = d.get("message", {}).get("content")
                        if isinstance(text, str) and not text.startswith("<"):
                            first = " ".join(text.split())[:300]
    except OSError:
        pass
    return custom or first or "(nothing said)"


def stored(name: str) -> list[Stored]:
    """The sessions kept for a project, last used first."""
    d, live = folder(name), projects.live_ids()
    if not projects.valid_name(name) or d.is_symlink():
        return []
    out = []
    for f in d.glob("*.jsonl"):
        sid = f.stem
        if not projects.SESSION_ID_RE.match(sid) or f.is_symlink() or not f.is_file():
            continue
        st = f.stat()
        out.append(Stored(sid, title(f), st.st_size + _size(d / sid),
                          datetime.fromtimestamp(st.st_mtime, timezone.utc), sid in live))
    return sorted(out, key=lambda s: s.modified, reverse=True)


def delete(name: str, ids: list[str]) -> tuple[bool, str]:
    """Sessions that are not running, to the trash - each with its <id>/."""
    if not projects.valid_name(name):
        return False, "No such project."
    d, live = folder(name), projects.live_ids()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target, n = trash_dir(name) / stamp, 1
    while target.exists():  # twice in one second: never overwrite
        target, n = trash_dir(name) / f"{stamp}.{n}", n + 1
    n = 0
    for sid in dict.fromkeys(ids):
        f = d / f"{sid}.jsonl"
        if (not projects.SESSION_ID_RE.match(sid) or sid in live or d.is_symlink()
                or f.is_symlink() or not f.is_file()):
            continue
        target.mkdir(parents=True, exist_ok=True)
        f.rename(target / f.name)
        if (d / sid).is_dir() and not (d / sid).is_symlink():
            (d / sid).rename(target / sid)
        n += 1
    if not n:
        return False, "No such sessions - a running one stays."
    return True, f"{n} session(s) of {name} moved to the trash (~/.claude/projects/{TRASH}/)."


def delete_all(names: list[str]) -> tuple[bool, str]:
    """Every stored session of these projects to the trash - not a running one."""
    done, kept = [], 0
    for name in dict.fromkeys(names):
        if not projects.valid_name(name) or not (projects.root() / name).is_dir():
            continue
        ss = stored(name)
        kept += sum(s.running for s in ss)
        ids = [s.id for s in ss if not s.running]
        if ids and delete(name, ids)[0]:
            done.append(f"{len(ids)} of {name}")
    if not done:
        return False, "No sessions to delete" + (f" - {kept} running session(s) stay." if kept else ".")
    return True, (f"Sessions moved to the trash: {', '.join(done)}."
                  + (f" {kept} running session(s) stay." if kept else ""))


def trash(name: str) -> tuple[int, int]:
    """Sessions in the project's trash and their bytes."""
    d = trash_dir(name)
    if d.is_symlink() or not d.is_dir():
        return 0, 0
    return sum(1 for _ in d.glob("*/*.jsonl")), _size(d)


@dataclass
class Trashed:
    stamp: str      # its folder in the trash
    id: str
    title: str
    size: int
    deleted: datetime


def in_trash(name: str) -> list[Trashed]:
    """The project's deleted sessions, last deleted first."""
    d = trash_dir(name)
    if not projects.valid_name(name) or d.is_symlink() or not d.is_dir():
        return []
    out = []
    for f in d.glob("*/*.jsonl"):
        stamp, sid = f.parent.name, f.stem
        if STAMP_RE.match(stamp) and trash_file(name, stamp, sid):
            out.append(Trashed(stamp, sid, title(f), f.stat().st_size + _size(f.parent / sid),
                               datetime.strptime(stamp[:15], "%Y%m%d-%H%M%S").astimezone()))
    return sorted(out, key=lambda t: (t.deleted, t.id), reverse=True)


def trash_file(name: str, stamp: str, sid: str) -> Path | None:
    """A deleted session's transcript, or None."""
    if not (projects.valid_name(name) and STAMP_RE.match(stamp) and projects.SESSION_ID_RE.match(sid)):
        return None
    d = trash_dir(name) / stamp
    f = d / f"{sid}.jsonl"
    if trash_dir(name).is_symlink() or d.is_symlink() or f.is_symlink() or not f.is_file():
        return None
    return f


def stored_file(name: str, sid: str) -> Path | None:
    """A kept session's transcript, or None."""
    if not (projects.valid_name(name) and projects.SESSION_ID_RE.match(sid)):
        return None
    f = folder(name) / f"{sid}.jsonl"
    if folder(name).is_symlink() or f.is_symlink() or not f.is_file():
        return None
    return f


def restore(name: str, stamp: str, sid: str) -> tuple[bool, str]:
    """A deleted session back to where Claude finds it (claude --resume)."""
    f, d = trash_file(name, stamp, sid), folder(name)
    if f is None:
        return False, "Not in the trash."
    if d.is_symlink() or (d / f.name).exists() or (d / sid).exists():
        return False, "A session with that id is there already - left in the trash."
    d.mkdir(parents=True, exist_ok=True)
    f.rename(d / f.name)
    if (f.parent / sid).is_dir() and not (f.parent / sid).is_symlink():
        (f.parent / sid).rename(d / sid)
    try:
        f.parent.rmdir()  # its trash folder, if nothing else is in it
    except OSError:
        pass
    return True, f"Session {sid[:8]} restored to {name}."


@dataclass
class Message:
    role: str       # "you" or "claude"
    text: str
    when: datetime | None


def _when(ts: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None


def messages(f: Path) -> list[Message]:
    """What was said: your messages and Claude's answers as text - no tool
    calls, their results or thinking. Claude's texts between two of your
    messages come as one."""
    out: list[Message] = []
    try:
        fh = f.open(encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fh:
        for line in fh:
            if '"user"' not in line and '"assistant"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = d.get("type")
            if kind not in ("user", "assistant") or d.get("isMeta") or d.get("isSidechain"):
                continue
            content = d.get("message", {}).get("content")
            if isinstance(content, str):
                parts = [content]
            elif isinstance(content, list):
                parts = [str(c.get("text", "")) for c in content
                         if isinstance(c, dict) and c.get("type") == "text"]
            else:
                continue
            text = "\n\n".join(x for x in parts if x).strip()
            if not text or (kind == "user" and text.startswith("<")):
                continue
            role = "you" if kind == "user" else "claude"
            if out and role == "claude" and out[-1].role == "claude":
                out[-1].text += "\n\n" + text
            else:
                out.append(Message(role, text, _when(d.get("timestamp"))))
    return out


def trashed() -> list[tuple[str, int, int]]:
    """Projects with deleted sessions in the trash: name, sessions, bytes."""
    return [(name, *t) for name in projects.project_names() if (t := trash(name))[0]]


def _all_trashed() -> list[Path]:
    """Every project's folder in the trash - also of projects no longer there."""
    root = trash_root()
    if root.is_symlink() or not root.is_dir():
        return []
    return [d for d in root.iterdir() if d.is_dir() and not d.is_symlink()]


def all_in_trash() -> int:
    return sum(1 for d in _all_trashed() for _ in d.glob("*/*.jsonl"))


def empty_all() -> int:
    """Every deleted session for good; returns how many."""
    n = all_in_trash()
    for d in _all_trashed():
        shutil.rmtree(d, ignore_errors=True)
    return n


def empty_trash(name: str) -> tuple[bool, str]:
    if not projects.valid_name(name):
        return False, "No such project."
    d = trash_dir(name)
    if d.is_symlink():
        return False, "The trash is a symlink - left alone."
    count, _ = trash(name)
    shutil.rmtree(d, ignore_errors=True)
    return True, f"Trash emptied ({count} session(s) of {name} deleted for good)."
