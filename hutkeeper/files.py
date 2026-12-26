"""Files: the place you and Claude share, ~/Files/<project>/... on this machine.

One folder per project, with folders of any depth below it. Claude leaves
files there for you (in Remote Control SendUserFile has nowhere to put
them) and finds there what you upload (claude-user.md); the Files page
browses it, shows a file in a page of Hutkeeper (a PDF's pages drawn as
images - the iPhone web app has no Back from a file opened on its own),
downloads, zips, sends, renames, uploads and deletes.

No path is taken from a request as it is: every name in it is checked on its
own (valid_part), the first one must be a project's, and no link is followed
on the way. Only regular files count - a symlink could point anywhere.

An upload streams into a hidden file next to its place, never into /tmp (RAM
on this machine). Whatever is in the way of an upload, and whatever is deleted, moves
to the trash: ~/Files/.trash/<project>/<time>/<name>, one item per
<time> folder and its former folder in .from beside it - Restore puts it back
there. Only "Empty trash" removes for good.
"""

import io
import lzma
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO

import pyzipper

from . import projects

TRASH = ".trash"
FROM = ".from"           # in a trash folder: where its item was, below the project
RESERVE = 2 << 30        # an upload never leaves the machine's disk with less than 2 GB free
MAX_DEPTH = 32
SEARCH_MAX = 300
STAMP_RE = re.compile(r"^\d{8}-\d{6}(?:\.\d+)?\Z")

# Shown in the browser; everything else is only offered as a download. Text
# goes out as text/plain (with nosniff), so an .html or .svg never runs as a
# page of Hutkeeper's own origin.
_TEXT = "text/plain; charset=utf-8"
INLINE = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
          ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp",
          ".txt": _TEXT, ".md": _TEXT, ".csv": _TEXT, ".json": _TEXT, ".log": _TEXT}


def root() -> Path:
    return Path(os.environ.get("HUTKEEPER_FILES", Path.home() / "Files"))


def trash_dir() -> Path:
    return root() / TRASH


# --- names and paths --------------------------------------------------------------

def valid_part(name: str) -> bool:
    """One file or folder name: no path in it, nothing hidden."""
    try:
        return (bool(name) and not name.startswith(".") and not any(c in name for c in "/\\\0")
                and len(name.encode()) <= 255)
    except UnicodeEncodeError:  # a name on the disk that is no UTF-8: no link could name it
        return False


def split(rel: str) -> list[str] | None:
    """'<project>/<a>/<b>' as checked names, or None."""
    ps = rel.split("/")
    if len(ps) > MAX_DEPTH or not all(valid_part(p) for p in ps) or not projects.valid_name(ps[0]):
        return None
    return ps


def new_name(name: str) -> str:
    """A name about to be made, as Claude would type it: NFC (macOS and iOS
    send umlauts decomposed), no blanks around it."""
    return unicodedata.normalize("NFC", name).strip()


def _regular(p: Path) -> os.stat_result | None:
    try:
        st = p.lstat()
    except OSError:
        return None
    return st if stat.S_ISREG(st.st_mode) else None


def resolve(rel: str) -> Path | None:
    """The file or folder behind a path, or None - no link on the way."""
    ps = split(rel)
    if ps is None:
        return None
    p = root()
    for part in ps:
        p = p / part
        if p.is_symlink():
            return None
    return p if p.is_dir() or _regular(p) else None


def rel_of(p: Path) -> str:
    return p.relative_to(root()).as_posix()


# --- what a page lists ------------------------------------------------------------

@dataclass
class Entry:
    rel: str            # <project>/<path>
    name: str
    is_dir: bool
    files: int          # in a folder, all the way down
    size: int
    modified: datetime


def _walk(d: Path) -> tuple[int, int, float]:
    """Files, bytes and the newest change below a folder - links not
    followed, hidden things (also unfinished uploads) left out."""
    n = size = 0
    newest = d.lstat().st_mtime
    for dirpath, dirs, names in os.walk(d):
        dirs[:] = [x for x in dirs if not x.startswith(".")]
        for name in names:
            st = None if name.startswith(".") else _regular(Path(dirpath) / name)
            if st:
                n, size, newest = n + 1, size + st.st_size, max(newest, st.st_mtime)
    return n, size, newest


def _entry(p: Path) -> Entry | None:
    if not valid_part(p.name):
        return None
    if st := _regular(p):
        n, size, newest, is_dir = 1, st.st_size, st.st_mtime, False
    elif p.is_dir() and not p.is_symlink():
        (n, size, newest), is_dir = _walk(p), True
    else:
        return None
    return Entry(rel_of(p), p.name, is_dir, n, size, datetime.fromtimestamp(newest, timezone.utc))


def _newest_first(es: Iterable[Entry | None]) -> list[Entry]:
    return sorted((e for e in es if e), key=lambda e: e.modified, reverse=True)


def folders() -> list[Entry]:
    """The project folders, the one with the newest file first."""
    try:
        ps = [p for p in root().iterdir() if projects.valid_name(p.name)]
    except OSError:
        return []
    return [e for e in _newest_first(map(_entry, ps)) if e.is_dir]


def listing(d: Path) -> list[Entry]:
    """A folder's content: folders first, each part newest first."""
    try:
        es = _newest_first(map(_entry, d.iterdir()))
    except OSError:
        return []
    return [e for e in es if e.is_dir] + [e for e in es if not e.is_dir]


def search(q: str) -> list[Entry]:
    """Files whose path below ~/Files holds every word, newest first."""
    words = q.lower().split()
    if not words:
        return []
    out = []
    for top in folders():
        for dirpath, dirs, names in os.walk(root() / top.name):
            dirs[:] = [x for x in dirs if valid_part(x)]
            for name in names:
                p = Path(dirpath) / name
                rel = rel_of(p)
                if valid_part(name) and all(w in rel.lower() for w in words):
                    out.append(_entry(p))
    return _newest_first(out)[:SEARCH_MAX]


# --- trash ----------------------------------------------------------------------------

def _slot(project: str, stamp: str = "") -> Path:
    """A new folder in the trash for one item."""
    stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
    d, n = trash_dir() / project / stamp, 1
    while d.exists() or d.is_symlink():  # twice in one second: never overwrite
        d, n = trash_dir() / project / f"{stamp}.{n}", n + 1
    d.mkdir(parents=True)
    return d


def _to_trash(p: Path) -> None:
    """p (anything below a project's folder) into a trash folder of its own."""
    project, *_ = rel_of(p).split("/")
    origin = p.parent.relative_to(root() / project).as_posix()
    d = _slot(project)
    (d / FROM).write_text("" if origin == "." else origin)
    p.rename(d / p.name)


def delete(rels: Iterable[str]) -> tuple[bool, str]:
    """Files and folders below a project's folder to the trash - never the
    project's folder itself, Claude puts its files there."""
    n = 0
    for rel in dict.fromkeys(rels):
        p = resolve(rel)
        if p is not None and "/" in rel:
            _to_trash(p)
            n += 1
    if not n:
        return False, "No such files or folders."
    return True, f"{n} item(s) moved to the trash."


@dataclass
class Trashed:
    project: str
    stamp: str          # its folder in the trash
    name: str
    origin: str         # the folder it was in, below the project ("" = at the top)
    is_dir: bool
    files: int
    size: int
    deleted: datetime


def _item(d: Path) -> Path | None:
    """The one thing a trash folder holds."""
    try:
        items = [p for p in d.iterdir() if valid_part(p.name)]
    except OSError:
        return None
    return items[0] if len(items) == 1 else None


def _origin(d: Path) -> str:
    try:
        origin = (d / FROM).read_text().strip()
    except OSError:
        return ""
    return origin if not origin or all(valid_part(x) for x in origin.split("/")) else ""


def trashed() -> list[Trashed]:
    """What the trash holds, last deleted first."""
    out = []
    for project in sorted(p.name for p in _dirs(trash_dir()) if projects.valid_name(p.name)):
        for d in _dirs(trash_dir() / project):
            item = _item(d) if STAMP_RE.match(d.name) else None
            e = _entry(item) if item else None
            if e:
                when = datetime.strptime(d.name[:15], "%Y%m%d-%H%M%S").astimezone()
                out.append(Trashed(project, d.name, e.name, _origin(d), e.is_dir, e.files, e.size, when))
    return sorted(out, key=lambda t: (t.deleted, t.stamp), reverse=True)


def _dirs(d: Path) -> list[Path]:
    try:
        return [p for p in d.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        return []


def trash_item(project: str, stamp: str) -> Path | None:
    """The item in one trash folder, or None."""
    d = trash_dir() / project
    if not projects.valid_name(project) or not STAMP_RE.match(stamp) or d.is_symlink():
        return None
    d = d / stamp
    if d.is_symlink() or not d.is_dir():
        return None
    item = _item(d)
    return item if item and (_regular(item) or (item.is_dir() and not item.is_symlink())) else None


def restore(project: str, stamp: str) -> tuple[bool, str]:
    """Back to the folder it was in (made again if gone); a thing there of the
    same name stays, the restored one becomes <name>-restored (-2, -3 …)."""
    item = trash_item(project, stamp)
    if item is None:
        return False, "Not in the trash."
    origin = _origin(item.parent)
    d, why = _make_dirs(project, origin.split("/") if origin else [], trash_in_way=False)
    if d is None:
        return False, why
    stem, suffix = (item.name, "") if item.is_dir() else (Path(item.name).stem, Path(item.name).suffix)
    target, n = d / item.name, 1
    while target.exists() or target.is_symlink():
        target, n = d / f"{stem}-restored{'' if n == 1 else f'-{n}'}{suffix}", n + 1
    item.rename(target)
    shutil.rmtree(item.parent, ignore_errors=True)  # its trash folder: .from is all that is left
    return True, f"{item.name} restored to {rel_of(target)}."


def trash() -> tuple[int, int]:
    """Items in the trash and their bytes."""
    ts = trashed()
    return len(ts), sum(t.size for t in ts)


def empty_trash() -> tuple[bool, str]:
    count, _ = trash()
    if trash_dir().is_symlink():
        return False, "The trash is a symlink - left alone."
    shutil.rmtree(trash_dir(), ignore_errors=True)
    return True, f"Trash emptied ({count} item(s) deleted for good)."


# --- making, renaming, uploading -----------------------------------------------------

def _make_dirs(project: str, ps: list[str], trash_in_way: bool = True) -> tuple[Path | None, str]:
    """~/Files/<project>/<ps...>, made where missing. The project's folder only
    for a project in ~/Projects or one that has a folder here already. What
    is in the way (a file where a folder should be) goes to the trash - or,
    without trash_in_way, nothing is made."""
    top = root() / project
    if top.is_symlink() or not projects.valid_name(project) or not (
            top.is_dir() or (projects.root() / project).is_dir()):
        return None, "No such project."
    top.mkdir(parents=True, exist_ok=True)
    d = top
    for part in ps:
        d = d / part
        if d.is_symlink() or (d.exists() and not d.is_dir()):
            if not trash_in_way:
                return None, f"{rel_of(d)} is in the way - nothing changed."
            _to_trash(d)
        d.mkdir(exist_ok=True)
    return d, ""


def target(rel: str) -> tuple[Path | None, str]:
    """Where an upload to <project>/<path> goes, its folders made; (None, why)
    if it may not."""
    ps = split(new_name(rel))
    if ps is None or len(ps) < 2:
        return None, "Not a name Hutkeeper takes (hidden, or too long)."
    d, why = _make_dirs(ps[0], ps[1:-1])
    return (d / ps[-1], "") if d else (None, why)


def room_for(size: int) -> bool:
    try:
        return shutil.disk_usage(root()).free - size >= RESERVE
    except OSError:
        return False


@contextmanager
def incoming(t: Path) -> Iterator[BinaryIO]:
    """A hidden file next to t to write an upload into; once complete it
    takes t's place (what was there goes to the trash). Gone on any error."""
    fd, name = tempfile.mkstemp(prefix=".upload-", dir=t.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            yield f
        if t.exists() or t.is_symlink():
            _to_trash(t)
        tmp.rename(t)
    finally:
        tmp.unlink(missing_ok=True)


def rename(rel: str, name: str) -> tuple[bool, str]:
    """A file or folder below a project's folder gets another name, in place."""
    p, name = resolve(rel), new_name(name)
    if p is None or "/" not in rel:
        return False, "No such file or folder."
    if not valid_part(name):
        return False, "Not a name Hutkeeper takes (empty, hidden, with / or too long)."
    t = p.parent / name
    if t.exists() or t.is_symlink():
        return False, f"{name} is there already - nothing renamed."
    p.rename(t)
    return True, f"{p.name} renamed to {name}."


def make_folder(rel: str, name: str) -> tuple[bool, str]:
    """A new, empty folder in the folder rel."""
    d, name, ps = resolve(rel), new_name(name), split(rel)
    if d is None or not d.is_dir():
        return False, "No such folder."
    if not valid_part(name):
        return False, "Not a name Hutkeeper takes (empty, hidden, with / or too long)."
    if len(ps) >= MAX_DEPTH:
        return False, "Nested too deep - no folder made."
    t = d / name
    if t.exists() or t.is_symlink():
        return False, f"{name} is there already - nothing made."
    t.mkdir()
    return True, f"Folder {name} made."


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Finder writes UTF-8 names without the flag that says so."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("utf-8")
        except UnicodeError:
            pass
    return name.replace("\\", "/")


def unzip(z: Path) -> str:
    """A ZIP turns into what it holds, next to it and file by file like an
    upload: as it is if it holds one folder (as Files on the iPhone packs
    one), else in a folder named after the ZIP. Hidden entries and __MACOSX
    stay out. The ZIP itself then goes - it is only how a folder travels, its
    original stays on the device. What happened, in a few words."""
    base, n, deep = rel_of(z.parent), 0, 0
    try:
        with zipfile.ZipFile(z) as zf:
            items = []
            for info in zf.infolist():
                ps = new_name(_zip_name(info)).strip("/").split("/")
                if not info.is_dir() and ps[0] != "__MACOSX" and all(valid_part(p) for p in ps):
                    items.append((ps, info))
            if not items:
                return f"{z.name} holds nothing to unpack - it stays as it is."
            if not room_for(sum(i.file_size for _, i in items)):
                return f"{z.name} stays packed: unpacked it would not fit on this machine's disk."
            tops = {ps[0] for ps, _ in items}
            if len(tops) > 1 or any(len(ps) == 1 for ps, _ in items):
                items, tops = [([z.stem, *ps], i) for ps, i in items], {z.stem}
            for ps, info in items:
                t, _ = target("/".join([base, *ps]))
                if t is None:  # nested too deep
                    deep += 1
                    continue
                with zf.open(info) as src, incoming(t) as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
                n += 1
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, OSError,
            zlib.error, lzma.LZMAError) as e:
        return f"{z.name} could not be unpacked ({e}) - it stays, {n} file(s) came out."
    if deep:
        return f"{z.name} stays: {deep} file(s) in it are nested too deep, {n} came out."
    if z.is_file():  # what came out may have taken its place, it is in the trash then
        z.unlink()
    return f"{z.name} unpacked: {n} file(s) in {base}/{tops.pop()}/."


# --- zip of what was picked ------------------------------------------------------------

def zip_items(rels: Iterable[str]) -> list[tuple[Path, str]]:
    """The files behind picked files and folders, each with its name in the
    zip: its path from the folder the picks share."""
    paths = [p for p in (resolve(r) for r in dict.fromkeys(rels)) if p is not None]
    if not paths:
        return []
    base = Path(os.path.commonpath([str(p.parent) for p in paths]))
    out: dict[Path, str] = {}  # each once, also when a folder and something in it are picked
    for p in paths:
        if not p.is_dir():
            out[p] = p.relative_to(base).as_posix()
            continue
        for dirpath, dirs, names in os.walk(p):
            dirs[:] = sorted(x for x in dirs if valid_part(x))
            for name in sorted(names):
                f = Path(dirpath) / name
                if valid_part(name) and _regular(f):
                    out[f] = f.relative_to(base).as_posix()
    return list(out.items())


class _Chunks(io.RawIOBase):
    """Write-only and not seekable: zipfile then writes data descriptors,
    and what it wrote so far can be handed out at any time."""

    def __init__(self) -> None:
        self.buf = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        self.buf += b
        return len(b)

    def take(self) -> bytes:
        out, self.buf = bytes(self.buf), bytearray()
        return out


def zip_stream(items: list[tuple[Path, str]], password: str = "") -> Iterator[bytes]:
    """A zip of the files, in pieces of about 1 MB - never all of it in memory
    or on this machine's disk. Files gone meanwhile are skipped. With a password:
    AES-256, see _aes_zip."""
    if password:
        yield from _aes_zip(items, password)
        return
    out = _Chunks()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for p, name in items:
            if not _regular(p):
                continue
            info = zipfile.ZipInfo.from_file(p, name)
            info.compress_type = zipfile.ZIP_DEFLATED
            with p.open("rb") as src, z.open(info, "w") as dst:
                while chunk := src.read(1 << 20):
                    dst.write(chunk)
                    yield out.take()
    yield out.take()


MIN_PASSWORD = 8
_encrypting = threading.Lock()  # one at a time: each needs its size on the disk


def no_encrypted_zip(items: list[tuple[Path, str]]) -> str:
    """Why these files cannot become an encrypted zip now, or ''."""
    if _encrypting.locked():
        return "Another encrypted ZIP is being made - try again in a moment."
    if not room_for(sum(st.st_size for p, _ in items if (st := _regular(p)))):
        return "Not enough room on this machine's disk for an encrypted ZIP of that."
    return ""


def _aes_zip(items: list[tuple[Path, str]], password: str) -> Iterator[bytes]:
    """Encrypted (WinZip AES-256). Written to a
    nameless temp file under ~/Files first - not /tmp, that is RAM on this machine -
    so each entry carries its sizes up front like any other ZIP,
    which open in macOS, Windows 11, 7-Zip and iOS Files."""
    with tempfile.TemporaryFile(dir=root()) as tmp:
        if not _encrypting.acquire(blocking=False):  # no thread waits here
            raise RuntimeError("another encrypted ZIP is being made")
        try:
            _write_aes(tmp, items, password)
        finally:
            _encrypting.release()
        tmp.seek(0)
        while chunk := tmp.read(1 << 20):
            yield chunk


def _write_aes(tmp: BinaryIO, items: list[tuple[Path, str]], password: str) -> None:
    with pyzipper.AESZipFile(tmp, "w", compression=pyzipper.ZIP_DEFLATED, encryption=pyzipper.WZ_AES) as z:
        z.setpassword(password.encode())
        for p, name in items:
            if _regular(p):
                z.write(p, name, compresslevel=1)


# --- preview: what the viewer page shows ----------------------------------------------

MAX_PAGES = 100                         # more: the rest only by download
TEXT_PREVIEW = 512 * 1024
# A PDF of a few bytes can ask for a picture of many GB
_LIMITS = ["prlimit", "--as=1000000000", "--cpu=20", "--"]


def pdf_pages(p: Path) -> tuple[int, list[tuple[float, float]]]:
    """Page count and the size (pt, as shown) of the first MAX_PAGES pages;
    (0, []) if poppler cannot read the file."""
    out = projects.run([*_LIMITS, "pdfinfo", "-f", "1", "-l", str(MAX_PAGES), str(p)])
    total = re.search(r"^Pages:\s+(\d+)", out, re.M)
    rot = {int(n): int(r) for n, r in re.findall(r"^Page\s+(\d+) rot:\s+(\d+)", out, re.M)}
    sizes = []
    for n, w, h in re.findall(r"^Page\s+(\d+) size:\s+([\d.]+) x ([\d.]+)", out, re.M):
        sizes.append((float(h), float(w)) if rot.get(int(n), 0) % 180 else (float(w), float(h)))
    return (int(total[1]) if total else 0), sizes


def pdf_page_png(p: Path, n: int) -> bytes | None:
    """Page n (from 1) as a PNG, 1240 px wide - sharp on a phone."""
    try:
        r = subprocess.run([*_LIMITS, "pdftoppm", "-png", "-singlefile", "-f", str(n), "-l", str(n),
                            "-scale-to-x", "1240", "-scale-to-y", "-1", str(p)],
                           capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def text_head(p: Path) -> tuple[str, bool]:
    """The start of a text file, and whether there is more."""
    with p.open("rb") as f:
        data = f.read(TEXT_PREVIEW + 1)
    return data[:TEXT_PREVIEW].decode("utf-8", "replace"), len(data) > TEXT_PREVIEW
