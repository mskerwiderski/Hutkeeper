import io
import os
import shutil
import zipfile

import pytest
from starlette.testclient import TestClient

from conftest import as_, person
from hutkeeper import files, web

HOST = "https://hut.example.ts.net"
OWNER = {**as_("owner@example.com"), "Origin": HOST}
VIEWER = {**as_("v@example.com"), "Origin": HOST}


@pytest.fixture
def fs(tmp_path, monkeypatch):
    """~/Projects/A and B; ~/Files/A with report.pdf, page.html, Docs/Sub/b.txt, a
    link to a secret and a hidden file; a link as a project folder."""
    for p in ("A", "B"):
        (tmp_path / "Projects" / p).mkdir(parents=True)
    root = tmp_path / "Files"
    (root / "A/Docs/Sub").mkdir(parents=True)
    (root / "A/report.pdf").write_bytes(b"%PDF-1.4 x")
    (root / "A/page.html").write_text("<script>alert(1)</script>")
    (root / "A/Docs/Sub/b.txt").write_text("b")
    (root / "A/.hidden").write_text("x")
    (tmp_path / "id_ed25519").write_text("SECRET")
    (root / "A/key").symlink_to(tmp_path / "id_ed25519")
    (root / "Linked").symlink_to(tmp_path)
    monkeypatch.setenv("HUTKEEPER_ROOT", str(tmp_path / "Projects"))
    monkeypatch.setenv("HUTKEEPER_FILES", str(root))
    person("owner@example.com", "owner", outside=True)
    person("v@example.com", "view")
    return root


@pytest.fixture
def client(fs):
    return TestClient(web.app, base_url=HOST)


def put(client, path, body=b"x", dir="A", headers=OWNER, **extra):
    return client.post("/files/-/upload", params={"dir": dir, "path": path, **extra},
                       content=body, headers=headers)


# --- names, paths, listing ----------------------------------------------------------

def test_resolve_only_names_no_links(fs):
    assert files.resolve("A/Docs/Sub/b.txt") == fs / "A/Docs/Sub/b.txt"
    assert files.resolve("A/Docs") == fs / "A/Docs"
    for bad in ("A/key", "Linked", "Linked/id_ed25519", "A/.hidden", "A/../A", "../A", "",
                "A//Docs", "A/Docs/", ".trash", "A/missing", "-/trash"):
        assert files.resolve(bad) is None, bad


def test_folders_and_listing(fs):
    os.utime(fs / "A/report.pdf", (1, 1))
    assert [e.name for e in files.folders()] == ["A"]
    es = files.listing(fs / "A")
    assert [(e.name, e.is_dir) for e in es] == [("Docs", True), ("page.html", False), ("report.pdf", False)]
    assert es[0].files == 1 and es[0].rel == "A/Docs"


def test_search_by_path_words(fs):
    assert [e.rel for e in files.search("docs b.txt")] == ["A/Docs/Sub/b.txt"]
    assert [e.rel for e in files.search("REPORT")] == ["A/report.pdf"]
    assert files.search("id_ed25519") == [] and files.search("  ") == []


def test_pages_root_folder_search(client, fs):
    text = client.get("/files", headers=OWNER).text
    assert 'href="/files/A"' in text and "Linked" not in text and 'id="up-project"' in text
    text = client.get("/files/A/Docs", headers=OWNER).text
    assert '<a href="/files">Files</a> / <a href="/files/A">A</a> /' in text
    assert 'href="/files/A/Docs/Sub"' in text and 'data-dir="A/Docs"' in text
    assert 'value="A/Docs/Sub" data-size="1" data-dir=1' in text and 'data-rename="A/Docs/Sub"' in text
    text = client.get("/files?q=sub", headers=OWNER).text
    assert 'href="/files/A/Docs/Sub/b.txt?view"' in text and 'href="/files/A/Docs/Sub">A/Docs/Sub' in text
    assert client.get("/files/A/key", headers=OWNER).status_code == 404


def test_viewer_sees_but_does_not_change(client, fs):
    viewer = {**as_("v@example.com")}
    text = client.get("/files/A", headers=viewer).text
    assert 'id="up"' not in text and 'data-rename="' not in text and 'action="/files/-/delete"' not in text
    assert 'id="up-project"' not in client.get("/files", headers=viewer).text
    assert client.get("/files/A/report.pdf", headers=viewer).status_code == 200
    for h in (as_("x@example.com"), {}):
        r = client.get("/files/A/report.pdf", headers=h, follow_redirects=False)
        assert r.status_code == 303 and not r.content.startswith(b"%PDF")
    for url, data in (("/files/-/delete", {"f": "A/report.pdf"}), ("/files/-/rename", {"f": "A/report.pdf",
                      "name": "x.pdf"}), ("/files/-/empty", {})):
        assert client.post(url, data=data, headers=VIEWER).status_code == 403
        assert client.post(url, data=data, headers={**OWNER, "Origin": "https://evil.example"}).status_code == 403
    assert put(client, "x.txt", headers=VIEWER).status_code == 403
    assert (fs / "A/report.pdf").exists() and not (fs / "A/x.txt").exists()


def test_serve_inline_or_download_never_as_a_page(client):
    r = client.get("/files/A/report.pdf", headers=OWNER)
    assert r.headers["content-type"] == "application/pdf" and r.headers["content-disposition"].startswith("inline")
    r = client.get("/files/A/report.pdf?download=1", headers=OWNER)
    assert r.headers["content-disposition"].startswith("attachment")
    r = client.get("/files/A/page.html", headers=OWNER)
    assert r.headers["content-type"] == "application/octet-stream"
    assert r.headers["content-security-policy"] == "sandbox" and r.headers["x-content-type-options"] == "nosniff"


# --- upload ------------------------------------------------------------------------

def test_upload_files_folders_replace(client, fs):
    assert put(client, "notes.txt", b"hello").json() == {"ok": True, "msg": ""}
    assert put(client, "New/Sub/a.pdf", b"%PDF", dir="A/Docs").status_code == 200
    assert (fs / "A/notes.txt").read_bytes() == b"hello"
    assert (fs / "A/Docs/New/Sub/a.pdf").read_bytes() == b"%PDF"
    put(client, "notes.txt", b"new")
    assert (fs / "A/notes.txt").read_bytes() == b"new"
    [t] = files.trashed()
    assert (t.name, t.origin) == ("notes.txt", "")
    assert put(client, "Müller.txt", b"u").status_code == 200 and (fs / "A/Müller.txt").exists()
    assert not list((fs / "A").glob(".upload-*"))


def test_upload_into_a_new_project_folder_only_for_a_project(client, fs):
    assert put(client, "x.txt", dir="B").status_code == 200 and (fs / "B/x.txt").exists()
    for d in ("C", "..", ".trash", "Linked", "-"):
        assert put(client, "x.txt", dir=d).status_code == 400, d
    for path in ("../../id_ed25519", ".ssh/authorized_keys", "a/../b", "", "x" * 256):
        assert put(client, path).status_code == 400, path
    (fs / "A/Out").symlink_to(fs.parent)  # a link in the way is moved, never followed
    assert put(client, "Out/id_ed25519", b"overwritten?").status_code == 200
    assert (fs.parent / "id_ed25519").read_text() == "SECRET"


def test_upload_needs_room(client, fs, monkeypatch):
    monkeypatch.setattr(files, "RESERVE", 1 << 62)
    assert put(client, "x.txt").status_code == 507 and not (fs / "A/x.txt").exists()


def zip_of(entries: dict[str, bytes]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return b.getvalue()


def test_zip_unpacks(client, fs):
    body = zip_of({"Fotos/a.jpg": b"a", "Fotos/Sub/b.txt": b"b", "__MACOSX/Fotos/._a.jpg": b"",
                   "Fotos/.DS_Store": b"", "../evil.txt": b"evil"})
    r = put(client, "Fotos.zip", body, dir="A/Docs", unzip="1")
    assert "2 file(s) in A/Docs/Fotos/" in r.json()["msg"]
    assert (fs / "A/Docs/Fotos/Sub/b.txt").exists() and not (fs / "A/Docs/Fotos.zip").exists()
    assert not (fs / "A/Docs/evil.txt").exists() and not (fs.parent / "evil.txt").exists()
    put(client, "Archiv.zip", zip_of({"a.pdf": b"a", "b.pdf": b"b"}), unzip="1")
    assert (fs / "A/Archiv/a.pdf").exists()
    raw = zip_of({"Akten/Gehalt Maerz.pdf": b"x"}).replace(b"Maerz", "März".encode())  # as Finder writes
    put(client, "Akten.zip", raw, unzip="1")
    assert (fs / "A/Akten/Gehalt März.pdf").exists()
    put(client, "keep.zip", zip_of({"a.pdf": b"a"}))
    assert (fs / "A/keep.zip").exists()
    assert "could not be unpacked" in put(client, "broken.zip", b"no zip", unzip="1").json()["msg"]


# --- rename, delete, trash ------------------------------------------------------------

def test_rename(client, fs):
    r = client.post("/files/-/rename", data={"f": "A/Docs", "name": " Akten ", "back": "/files/A"},
                    headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/files/A?")
    assert (fs / "A/Akten/Sub/b.txt").exists()
    assert files.rename("A/report.pdf", "Bericht März.pdf")[0] and (fs / "A/Bericht März.pdf").exists()
    for rel, name in (("A/page.html", "Akten"), ("A/page.html", ".env"), ("A/page.html", "a/b"),
                      ("A", "C"), ("A/key", "x"), ("A/missing", "x"), ("A/page.html", "")):
        assert not files.rename(rel, name)[0], (rel, name)
    r = client.post("/files/-/rename", data={"f": "A/page.html", "name": "x", "back": "https://evil.example"},
                    headers=OWNER, follow_redirects=False)
    assert r.headers["location"].startswith("/files?")


def test_delete_and_restore_where_it_was(client, fs):
    r = client.post("/files/-/delete", data={"f": ["A/Docs/Sub/b.txt", "A/report.pdf", "A", "A/key"],
                    "back": "/files/A/Docs"}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and "2%20item" in r.headers["location"]
    assert (fs / "A").is_dir() and (fs / "A/key").is_symlink()
    items = {t.name: t for t in files.trashed()}
    assert items["b.txt"].origin == "Docs/Sub" and items["report.pdf"].origin == ""
    shutil.rmtree(fs / "A/Docs")  # its folder is gone meanwhile: made again
    (fs / "A/report.pdf").write_text("a new one")
    assert files.restore("A", items["b.txt"].stamp)[0] and (fs / "A/Docs/Sub/b.txt").read_text() == "b"
    ok, msg = files.restore("A", items["report.pdf"].stamp)
    assert ok and (fs / "A/report-restored.pdf").read_bytes() == b"%PDF-1.4 x"
    assert files.trashed() == [] and not list((fs / ".trash/A").iterdir())
    for project, stamp in (("A", "x"), ("..", "20261017-120000"), ("A", "../..")):
        assert not files.restore(project, stamp)[0]


def test_trash_page_view_restore_empty(client, fs):
    files.delete(["A/report.pdf", "A/Docs"])
    pdf = next(t for t in files.trashed() if t.name == "report.pdf")
    url = f"/files/-/trash/A/{pdf.stamp}"
    text = client.get("/files/-/trash", headers={**as_("v@example.com")}).text
    assert url + "?view" in text and "<b>Docs/</b>" in text and "A/Docs" not in text
    assert 'action="/files/-/restore"' not in text
    r = client.get(url + "?view", headers=OWNER)
    assert 'href="/files/-/trash">Back to trash' in r.text and "data-send-one" not in r.text
    assert client.get(url, headers=OWNER).content.startswith(b"%PDF")
    assert client.get("/files/-/trash/A/..%2F..", headers=OWNER).status_code == 404
    assert "Trash (2)" in client.get("/files/A", headers=OWNER).text
    r = client.post("/files/-/empty", headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and files.trashed() == [] and (fs / "A/page.html").exists()


# --- zip and send -----------------------------------------------------------------------

def test_zip_of_files_and_folders(client, fs):
    r = client.post("/files/-/zip", data={"f": ["A/Docs", "A/report.pdf", "A/key", "../id_ed25519"]},
                    headers=VIEWER)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert z.namelist() == ["Docs/Sub/b.txt", "report.pdf"]
    r = client.post("/files/-/zip", data={"f": "A/Docs"}, headers=OWNER)
    assert "filename*=UTF-8''Docs.zip" in r.headers["content-disposition"]
    r = client.post("/files/-/zip", data={"f": ["A/report.pdf"]}, headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/files/A/report.pdf?download=1"
    r = client.post("/files/-/zip", data={"f": ["A/key"], "back": "/files/A"}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/files/A?")
    assert client.post("/files/-/zip", data={"f": "A/report.pdf"},
                       headers={**OWNER, "Origin": "https://evil.example"}).status_code == 403


def test_zip_for_send_encrypted(client, fs):
    import pyzipper
    r = client.post("/files/-/zip", data={"f": ["A/report.pdf"], "zip": "1"}, headers=OWNER)
    assert r.headers["content-type"] == "application/zip"
    r = client.post("/files/-/zip", data={"f": ["A/report.pdf", "A/page.html"], "password": "abcd-efgh"},
                    headers=OWNER)
    with pyzipper.AESZipFile(io.BytesIO(r.content)) as z:
        assert z.namelist() == ["report.pdf", "page.html"] and z.getinfo("report.pdf").flag_bits & 0x1
        z.setpassword(b"abcd-efgh")
        assert z.read("report.pdf") == b"%PDF-1.4 x"
    assert sorted(p.name for p in fs.iterdir()) == ["A", "Linked"]  # no temp file left
    r = client.post("/files/-/zip", data={"f": ["A/report.pdf"], "password": "short"}, headers=OWNER,
                    follow_redirects=False)
    assert r.status_code == 303 and "at%20least%208" in r.headers["location"]


def test_send_dialog_in_folder_and_viewer(client):
    text = client.get("/files/A", headers=OWNER).text
    assert 'id="fs-send"' in text and 'id="send"' in text and 'action="/files/-/zip"' in text
    r = client.get("/files/A/report.pdf?view", headers=OWNER)
    assert 'data-send-one="A/report.pdf" data-size="10"' in r.text and 'href="/files/A">Back to A' in r.text


# --- viewer ----------------------------------------------------------------------------

# a real PDF of two pages, 200 x 100 pt, the second turned by 90 degrees
TWO_PAGES = (b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
             b"2 0 obj<</Type/Pages/Kids[3 0 R 4 0 R]/Count 2/MediaBox[0 0 200 100]>>endobj\n"
             b"3 0 obj<</Type/Page/Parent 2 0 R>>endobj\n"
             b"4 0 obj<</Type/Page/Parent 2 0 R/Rotate 90>>endobj\n"
             b"trailer<</Root 1 0 R>>\n%%EOF\n")
poppler = pytest.mark.skipif(not shutil.which("pdftoppm"), reason="poppler-utils not installed")


@poppler
def test_viewer_shows_pdf_pages(client, fs):
    (fs / "A/Docs/two.pdf").write_bytes(TWO_PAGES)
    assert files.pdf_pages(fs / "A/Docs/two.pdf") == (2, [(200, 100), (100, 200)])
    r = client.get("/files/A/Docs/two.pdf?view", headers=OWNER)
    assert r.text.count('<img class="page"') == 2 and 'href="/files/A/Docs/two.pdf?download=1"' in r.text
    r = client.get("/files/A/Docs/two.pdf?page=2", headers=OWNER)
    assert r.headers["content-type"] == "image/png" and r.content.startswith(b"\x89PNG")
    for bad in ("3", "0", "x", "101"):
        assert client.get(f"/files/A/Docs/two.pdf?page={bad}", headers=OWNER).status_code == 404


def test_viewer_text_and_no_preview(client, fs):
    (fs / "A/notes.md").write_text("<b>hi</b>")
    r = client.get("/files/A/notes.md?view", headers=OWNER)
    assert "&lt;b&gt;hi&lt;/b&gt;" in r.text and 'data-url="/files/A/notes.md" data-name="notes.md"' in r.text
    r = client.get("/files/A/page.html?view", headers=OWNER)
    assert "No preview for .html" in r.text and "<script>alert" not in r.text


# --- moving in --------------------------------------------------------------------------

def test_new_folder(client, fs):
    text = client.get("/files/A/Docs", headers=OWNER).text
    assert 'data-mkdir="A/Docs"' in text and 'action="/files/-/mkdir"' in text
    assert "data-mkdir=" not in client.get("/files", headers=OWNER).text  # project folders come from projects
    r = client.post("/files/-/mkdir", data={"dir": "A/Docs", "name": " Gehalt 2026 ", "back": "/files/A/Docs"},
                    headers=OWNER, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/files/A/Docs?")
    assert (fs / "A/Docs/Gehalt 2026").is_dir()
    for rel, name in (("A/Docs", "Gehalt 2026"), ("A/Docs", ".git"), ("A/Docs", "a/b"), ("A/Docs", ""),
                      ("A/report.pdf", "x"), ("A/key", "x"), ("Linked", "x"), ("A/missing", "x")):
        assert not files.make_folder(rel, name)[0], (rel, name)
    assert client.post("/files/-/mkdir", data={"dir": "A", "name": "x"}, headers=VIEWER).status_code == 403
    assert 'data-mkdir="' not in client.get("/files/A", headers={**as_("v@example.com")}).text
    assert not (fs / "A/x").exists()


# --- hostile files and requests ----------------------------------------------------------

def test_a_name_that_is_no_utf8_breaks_no_page(client, fs):
    os.close(os.open(os.fsencode(fs / "A") + b"/bad\xff.txt", os.O_CREAT | os.O_WRONLY))
    assert client.get("/files/A", headers=OWNER).status_code == 200
    assert client.get("/files", params={"q": "bad"}, headers=OWNER).status_code == 200


def test_an_upload_says_how_long_it_is(client, fs):
    r = put(client, "x.txt", iter([b"x" * 10]))
    assert r.status_code == 411 and not (fs / "A/x.txt").exists()


def test_zip_that_replaces_itself_or_is_damaged(client, fs):
    assert put(client, "s.zip", zip_of({"s.zip/a.txt": b"a", "s.zip/b.txt": b"b"}), unzip="1").json()["ok"]
    assert (fs / "A/s.zip/a.txt").read_bytes() == b"a"
    good = zip_of({"a.txt": b"hello world, hello world, hello world" * 20})
    i = good.index(b"a.txt") + 5
    bad = good[:i] + b"\xff" * 12 + good[i + 12:]
    r = put(client, "bad.zip", bad, unzip="1")
    assert r.status_code == 200 and "could not be unpacked" in r.json()["msg"] and (fs / "A/bad.zip").exists()


def test_zip_with_files_too_deep_stays(client, fs):
    deep = "/".join(["d"] * 40) + "/x.txt"
    msg = put(client, "deep.zip", zip_of({"t/a.txt": b"a", "t/" + deep: b"x"}), unzip="1").json()["msg"]
    assert "too deep" in msg and (fs / "A/deep.zip").exists()


def test_encrypted_zip_needs_room_and_its_turn(client, fs, monkeypatch):
    form = {"f": ["A", "A/Docs", "A/Docs/Sub/b.txt"], "password": "correct-horse"}
    assert len(files.zip_items(form["f"])) == len(files.zip_items(["A"]))  # each file once
    with files._encrypting:
        r = client.post("/files/-/zip", data=form, headers=VIEWER, follow_redirects=False)
        assert r.status_code == 303 and "Another" in r.headers["location"]
    assert client.post("/files/-/zip", data=form, headers=VIEWER).content[:2] == b"PK"
    assert not files._encrypting.locked()
    monkeypatch.setattr(files, "RESERVE", 1 << 60)
    r = client.post("/files/-/zip", data=form, headers=VIEWER, follow_redirects=False)
    assert r.status_code == 303 and "room" in r.headers["location"]


@pytest.mark.skipif(not shutil.which("pdftoppm"), reason="no poppler")
def test_a_pdf_that_wants_gigabytes_does_not_get_them(client, fs):
    objs = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 1 14000]>>"]
    out, at = b"%PDF-1.4\n", []
    for n, o in enumerate(objs, 1):
        at.append(len(out))
        out += b"%d 0 obj" % n + o + b"endobj\n"
    x = len(out)
    out += b"xref\n0 4\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % a for a in at)
    (fs / "A/tall.pdf").write_bytes(out + b"trailer<</Size 4/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % x)
    r = client.get("/files/A/tall.pdf?page=1", headers=VIEWER)
    assert r.status_code == 404 or len(r.content) < 1000  # poppler gives up: an empty picture
