"""Files: browse, view, upload, send, rename, delete, and their trash."""

from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from anyio import CapacityLimiter, to_thread
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from .. import auth, files, projects
from .base import (
    OUTSIDE, ago, back, confirm_attr, denied, esc, file_url, flash_of, guard, human_size, live, page, refused,
    same_origin, who)


def _back_to(value: object) -> str:
    """Where an action returns to - only a page of Files."""
    v = str(value or "")
    return v if v.startswith("/files") and "//" not in v and "\\" not in v else "/files"


# "Send": picked files (or the one in the viewer) out through the device's
# share sheet - each as itself, or one ZIP, encrypted on request - or as a ZIP
# download. Nothing is
# sent from the machine. iOS shares only in direct answer to a tap, so the files (or
# the ZIP, built again when the password changes) are fetched beforehand, up
# to SHARE_MAX. A folder only goes as part of a ZIP. The password is made in
# the browser and only ever travels in a POST body; Hutkeeper never keeps it.
SHARE_MAX = 50 * 1024 * 1024

SEND_HTML = f"""<div class="modal" id="send" role="dialog" aria-modal="true" aria-labelledby="send-title" hidden>
<div class="modal-box send-box">
<div class="modal-head"><h2 id="send-title" class="first">Send</h2>
<button type="button" class="btn-ghost btn-sm" data-send-close aria-label="Close">Close</button></div>
<div class="modal-body">
<ul class="send-files" id="send-files"></ul>
<p class="muted small" id="send-total"></p>
<label class="checkbox"><input type="checkbox" id="send-zip"> As ZIP</label>
<label class="checkbox"><input type="checkbox" id="send-protect"> As encrypted ZIP (AES-256)</label>
<div class="send-password" hidden>
<div class="row"><input id="send-password" name="password" form="send-dl" autocomplete="off"
 spellcheck="false" autocapitalize="off" minlength="{files.MIN_PASSWORD}" maxlength="64"
 aria-label="Password for the ZIP"><button type="button" class="btn-ghost btn-sm" data-send-copy>Copy</button></div>
<p class="muted small">Send the password separately, e.g. by text message - Hutkeeper does not keep it. The names of the files stay
readable without it.</p>
</div>
<section class="send-way" id="send-share" hidden>
<h3>Share from this device</h3>
<p class="muted small">Mail, Messages, AirDrop … - from your own address.</p>
<p class="send-note small" hidden></p>
<button type="button" class="btn-sm" data-send-share disabled>Share</button>
</section>
<form class="send-way browser-only" id="send-dl" method="post" action="/files/-/zip">
<h3>Download as ZIP</h3>
<input type="hidden" name="zip" value="1">
<button class="btn-sm">Download ZIP</button>
</form>
</div></div></div>"""

SEND_JS = """<script>
RC.page(signal => {
  const dlg = document.getElementById('send');
  const $ = s => dlg.querySelector(s), pw = $('#send-password'), note = $('.send-note');
  const SHARE_MAX = %d, MIN_PASSWORD = %d;
  const st = {items: [], files: null, seq: 0, timer: 0};
  const folders = () => st.items.some(i => i.dir);
  const protect = () => $('#send-protect').checked, zipped = () => protect() || $('#send-zip').checked;
  const esc = s => s.replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
  const url = f => '/files/' + f.split('/').map(encodeURIComponent).join('/');
  function size(n) {
    for (const u of ['B', 'KB', 'MB', 'GB']) {
      if (n < 1024 || u === 'GB') return u === 'B' || u === 'KB' ? Math.round(n) + ' ' + u : n.toFixed(1) + ' ' + u;
      n /= 1024;
    }
  }
  function newPassword() {
    const abc = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789';
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), b => abc[b %% abc.length])
      .join('').match(/.{4}/g).join('-');
  }
  function tell(text) { note.textContent = text; note.hidden = !text; }
  async function fetchFiles() {
    if (!zipped()) return Promise.all(st.items.map(async i => {
      const r = await fetch(url(i.f));
      if (!r.ok) throw new Error();
      const b = await r.blob();
      return new File([b], i.f.split('/').pop(), {type: b.type});
    }));
    const body = new FormData();
    st.items.forEach(i => body.append('f', i.f));
    body.set('zip', '1');
    if (protect()) body.set('password', pw.value);
    const r = await fetch('/files/-/zip', {method: 'POST', body});
    if (!r.ok || r.headers.get('content-type') !== 'application/zip') throw new Error();
    const name = /filename="([^"]+)"/.exec(r.headers.get('content-disposition') || '');
    return [new File([await r.blob()], name ? name[1] : 'files.zip', {type: 'application/zip'})];
  }
  async function prepare() {
    const my = ++st.seq, btn = $('[data-send-share]');
    st.files = null;
    btn.disabled = true;
    pw.disabled = !protect();
    tell('');
    if (!navigator.canShare) return;
    $('#send-share').hidden = false;
    if (st.items.reduce((a, i) => a + i.size, 0) > SHARE_MAX)
      return tell('Too large to share from here (over ' + size(SHARE_MAX) + ').');
    if (protect() && pw.value.length < MIN_PASSWORD)
      return tell('The password needs at least ' + MIN_PASSWORD + ' characters.');
    btn.textContent = 'Preparing …';
    let files = null;
    try { files = await fetchFiles(); } catch (e) {}
    if (my !== st.seq) return;
    btn.textContent = 'Share';
    if (!files) return tell('The files could not be fetched.');
    if (!navigator.canShare({files})) return tell('This browser cannot share ' + (zipped() ? 'a ZIP.' : 'these files.'));
    st.files = files;
    btn.disabled = false;
  }
  window.openSend = items => {
    st.items = items;
    $('#send-files').innerHTML = items.map(i =>
      `<li><span class="send-name">${esc(i.f)}${i.dir ? '/' : ''}</span><span class="muted">${size(i.size)}</span></li>`).join('');
    $('#send-total').textContent = items.length + ' item(s) · ' + size(items.reduce((a, i) => a + i.size, 0));
    const form = $('#send-dl');
    form.querySelectorAll('input[name=f]').forEach(i => i.remove());
    items.forEach(i => form.insertAdjacentHTML('beforeend', `<input type="hidden" name="f" value="${esc(i.f)}">`));
    $('#send-protect').checked = false;
    $('#send-zip').checked = $('#send-zip').disabled = folders();  // a folder only goes zipped
    $('.send-password').hidden = true;
    pw.value = newPassword();
    dlg.hidden = false;
    prepare();
  };
  function close() { dlg.hidden = true; st.seq++; st.files = null; }
  dlg.addEventListener('click', e => {
    const t = e.target;
    if (t === dlg || t.closest('[data-send-close]')) close();
    else if (t.closest('[data-send-copy]') && navigator.clipboard) navigator.clipboard.writeText(pw.value).catch(() => {});
    else if (t.closest('[data-send-share]') && st.files)
      navigator.share({files: st.files}).catch(err => err.name === 'AbortError' || tell('Sharing did not work.'));
  });
  dlg.addEventListener('change', e => {
    const t = e.target;
    if (t.id === 'send-zip' && t.checked) $('#send-protect').checked = false;  // one ZIP or the other
    if (t.id === 'send-protect') {
      $('#send-zip').checked = !t.checked && folders();
      $('.send-password').hidden = !t.checked;
    }
    if (t.id === 'send-zip' || t.id === 'send-protect') prepare();
  });
  pw.addEventListener('input', () => {  // the ZIP made with the old password must not go out
    st.seq++;
    st.files = null;
    $('[data-send-share]').disabled = true;
    clearTimeout(st.timer);
    st.timer = setTimeout(prepare, 400);
  });
  $('#send-dl').addEventListener('submit', e => {
    if (protect() && pw.value.length < MIN_PASSWORD) {
      e.preventDefault();
      pw.reportValidity();
    }
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !dlg.hidden) close(); }, {signal});
  document.addEventListener('click', e => {
    const one = e.target.closest('[data-send-one]');
    if (one) openSend([{f: one.dataset.sendOne, size: +one.dataset.size}]);
  }, {signal});
});
</script>""" % (SHARE_MAX, files.MIN_PASSWORD)

# Picked files and folders (their paths) live in a Set, so a live refresh
# keeps them; the bar on top then zips, sends or deletes them. Rename and
# New folder ask for the name and post it.
FILES_JS = """<script>
RC.page(signal => {
  const form = document.getElementById('fs-sel');
  if (form) {
    const count = document.getElementById('fs-count'), picked = new Set();
    const boxes = () => [...document.querySelectorAll('input.pick')];
    function sync() {
      const there = new Set(boxes().map(b => b.value));
      picked.forEach(v => there.has(v) || picked.delete(v));
      boxes().forEach(b => { b.checked = picked.has(b.value); });
      const all = document.querySelector('input.pick-all'), n = picked.size;
      if (all) { all.checked = n > 0 && n === boxes().length; all.indeterminate = n > 0 && n < boxes().length; }
      form.hidden = !n;
      count.textContent = n + ' selected';
      const del = form.querySelector('button[value=delete]');
      if (del) del.dataset.confirm = `Delete ${n} item(s)? They move to the trash.`;
    }
    document.addEventListener('change', e => {
      const t = e.target;
      if (t.matches('input.pick')) t.checked ? picked.add(t.value) : picked.delete(t.value);
      else if (t.matches('input.pick-all')) boxes().forEach(b => t.checked ? picked.add(b.value) : picked.delete(b.value));
      else return;
      sync();
    }, {signal});
    document.getElementById('fs-clear').addEventListener('click', () => { picked.clear(); sync(); });
    document.getElementById('fs-send').addEventListener('click', () => openSend(boxes()
      .filter(b => picked.has(b.value)).map(b => ({f: b.value, size: +b.dataset.size, dir: !!b.dataset.dir}))));
    document.addEventListener('live-swap', sync, {signal});
    sync();
  }
  const ren = document.getElementById('fs-rename');
  if (ren) document.addEventListener('click', async e => {
    const b = e.target.closest('[data-rename]');
    if (!b) return;
    const name = await RC.prompt('Rename ' + b.dataset.name, b.dataset.name, 'Rename');
    if (!name || name === b.dataset.name) return;
    ren.elements.f.value = b.dataset.rename;
    ren.elements.name.value = name;
    ren.requestSubmit();
  }, {signal});
  const mk = document.getElementById('fs-mkdir');
  if (mk) document.addEventListener('click', async e => {
    const b = e.target.closest('[data-mkdir]');
    if (!b) return;
    const name = await RC.prompt('Name of the new folder', '', 'Create');
    if (!name || !name.trim()) return;
    mk.elements.dir.value = b.dataset.mkdir;
    mk.elements.name.value = name;
    mk.requestSubmit();
  }, {signal});
});
</script>"""

# Each file goes up as a request of its own - its bytes as the body, through
# XMLHttpRequest for the progress -, a folder's files with their path below it;
# hidden ones (.DS_Store, .git) stay home. Then the folder they went to opens
# with what happened. On the top page the project is picked (remembered per
# browser); in a folder they go there.
UPLOAD_JS = """<script>
RC.page(signal => {
  const form = document.getElementById('up');
  if (!form) return;
  const $ = s => form.querySelector(s), project = $('#up-project'), bar = $('progress'), state = $('#up-state');
  const KEY = 'hutkeeper.uploads.project';
  if (project) {
    try {
      const p = localStorage.getItem(KEY);
      if ([...project.options].some(o => o.value === p)) project.value = p;
    } catch (e) {}
    project.addEventListener('change', () => { try { localStorage.setItem(KEY, project.value); } catch (e) {} });
  }
  const dir = () => project ? project.value : form.dataset.dir;
  // iPhone and iPad pick no folder in a web page - a ZIP from Files instead
  if (/iP(hone|ad|od)/.test(navigator.userAgent) || (/Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1))
    $('[data-pick=up-folder]').hidden = true;
  form.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', () => $('#' + b.dataset.pick).click()));
  const size = n => n < 1048576 ? Math.round(n / 1024) + ' KB' : (n / 1048576).toFixed(1) + ' MB';
  const hidden = i => i.path.split('/').some(p => p.startsWith('.'));
  function send(item, progress) {
    return new Promise(done => {
      const x = new XMLHttpRequest(), q = new URLSearchParams({dir: dir(), path: item.path});
      if ($('#up-unzip').checked && /\\.zip$/i.test(item.path)) q.set('unzip', '1');
      x.open('POST', '/files/-/upload?' + q);
      x.upload.onprogress = e => progress(e.loaded);
      x.onload = () => {
        let d = {};
        try { d = JSON.parse(x.responseText); } catch (e) {}
        done(x.status === 200 ? d : {ok: false, msg: d.msg || (x.status === 401 ? 'signed out - load the page again' : 'HTTP ' + x.status)});
      };
      x.onerror = () => done({ok: false, msg: 'the connection broke off'});
      x.send(item.file);
    });
  }
  let busy = false;
  window.addEventListener('beforeunload', e => { if (busy) e.preventDefault(); }, {signal});
  RC.hold(() => busy ? 'Files are still going up - leave and stop them?' : '');
  async function upload(all) {
    const items = all.filter(i => !hidden(i)), skipped = all.length - items.length, to = dir();
    if (!items.length) return;
    const total = items.reduce((a, i) => a + i.file.size, 0), lines = [];
    let sent = 0, ok = 0;
    busy = true;
    form.querySelectorAll('input, select, button').forEach(i => { i.disabled = true; });
    $('.upstate').hidden = false;
    for (const [n, item] of items.entries()) {
      const show = loaded => {
        bar.value = total ? (sent + loaded) / total : 1;
        state.textContent = `${n + 1} of ${items.length} · ${size(sent + loaded)} of ${size(total)} · ${item.path}`;
      };
      show(0);
      const r = await send(item, show);
      sent += item.file.size;
      ok += !!r.ok;
      if (r.msg) lines.push(r.ok ? r.msg : `${item.path}: ${r.msg}`);
    }
    busy = false;
    const head = `${ok} of ${items.length} file(s) uploaded to ${to}.`
      + (skipped ? ` ${skipped} hidden file(s) left out.` : '');
    const more = lines.length > 12 ? [`… and ${lines.length - 12} more`] : [];
    RC.go('/files/' + to.split('/').map(encodeURIComponent).join('/') + '?msg='
      + encodeURIComponent([head, ...lines.slice(0, 12), ...more].join('\\n')));
  }
  $('#up-files').addEventListener('change', e => upload([...e.target.files].map(f => ({file: f, path: f.name}))));
  $('#up-folder').addEventListener('change', e =>
    upload([...e.target.files].map(f => ({file: f, path: f.webkitRelativePath || f.name}))));
});
</script>"""


def _upload_card(rel: str = "") -> str:
    """Upload into the folder rel - or, on the top page, into a project picked here."""
    pick, new_folder = "", (f'<button type="button" class="btn-ghost" data-mkdir="{esc(rel)}">New folder…</button>'
                            if rel else "")
    if not rel:
        opts = "".join(f'<option>{esc(n)}</option>' for n in projects.project_names())
        pick = f'<label>Project<select id="up-project">{opts}</select></label>'
    return f"""<form class="card narrow stack upcard" id="up" data-dir="{esc(rel)}" onsubmit="return false">
{pick}<input type="file" id="up-files" class="vh" multiple tabindex="-1" aria-hidden="true">
<input type="file" id="up-folder" class="vh" webkitdirectory tabindex="-1" aria-hidden="true">
<div class="actions"><button type="button" data-pick="up-files">Upload files…</button>
<button type="button" class="btn-ghost" data-pick="up-folder">Upload folder…</button>{new_folder}</div>
<label class="checkbox"><input type="checkbox" id="up-unzip" checked> Unpack ZIP files</label>
<div class="upstate" hidden><progress max="1" value="0"></progress>
<div class="small muted" id="up-state"></div></div>
</form>"""


def _row(e: files.Entry, operate: bool, here: str, show_path: bool = False) -> str:
    """One file or folder; here: the page to come back to after an action."""
    url = file_url(e.rel) + ("" if e.is_dir else "?view")
    where = ""
    if show_path:
        parent = e.rel.rsplit("/", 1)[0]
        where = f'<div class="small muted"><a href="{file_url(parent)}">{esc(parent)}</a></div>'
    count = f'<div class="small muted">{e.files} file(s)</div>' if e.is_dir else ""
    download = (f'<a class="btn-ghost btn-sm browser-only" href="{file_url(e.rel)}?download=1">Download</a>'
                if not e.is_dir else
                '<form method="post" action="/files/-/zip" class="inline browser-only">'
                f'<input type="hidden" name="f" value="{esc(e.rel)}">'
                '<button class="btn-ghost btn-sm">Download</button></form>')
    change = ""
    if operate:
        change = (f'<button type="button" class="btn-ghost btn-sm" data-rename="{esc(e.rel)}" '
                  f'data-name="{esc(e.name)}">Rename</button>'
                  f'<form method="post" action="/files/-/delete" class="inline" '
                  f'{confirm_attr(f"Delete {e.name}?")}><input type="hidden" name="f" value="{esc(e.rel)}">'
                  f'<input type="hidden" name="back" value="{esc(here)}">'
                  '<button class="btn-ghost btn-sm">Delete</button></form>')
    return (f'<tr><td class="pick"><input type="checkbox" class="pick" form="fs-sel" name="f" '
            f'value="{esc(e.rel)}" data-size="{e.size}"{" data-dir=1" if e.is_dir else ""} '
            f'aria-label="Select {esc(e.name)}"></td>'
            f'<td class="title"><a href="{url}">{"<b>" if e.is_dir else ""}{esc(e.name)}'
            f'{"/</b>" if e.is_dir else ""}</a>{where}{count}</td>'
            f'<td class="num" data-label="Size">{human_size(e.size)}</td>'
            f'<td class="small muted" data-label="Changed">{ago(e.modified)}</td>'
            f'<td class="actions"><div class="rowbtns">{download}{change}</div></td></tr>')


def _table(es: list[files.Entry], operate: bool, here: str, show_path: bool = False) -> str:
    rows = "".join(_row(e, operate, here, show_path) for e in es)
    return ('<div class="tablewrap"><table class="cards"><thead><tr><th class="pick">'
            '<input type="checkbox" class="pick-all" aria-label="Select all"></th><th>Name</th>'
            f'<th class="num">Size</th><th>Changed</th><th></th></tr></thead><tbody>{rows}</tbody>'
            '</table></div>')


def _selbar(operate: bool, here: str) -> str:
    return ('<form id="fs-sel" class="selbar" method="post" action="/files/-/zip" hidden>'
            f'<input type="hidden" name="back" value="{esc(here)}">'
            '<span id="fs-count"></span><div class="rowbtns">'
            '<button type="button" class="btn-sm" id="fs-send">Send…</button>'
            '<button class="btn-ghost btn-sm browser-only" name="do" value="zip">Download</button>'
            + ('<button class="btn-ghost btn-sm" name="do" value="delete" '
               'formaction="/files/-/delete">Delete</button>' if operate else "")
            + '<button type="button" class="btn-ghost btn-sm" id="fs-clear">Clear</button></div></form>'
            + (f'<form id="fs-rename" method="post" action="/files/-/rename" hidden>'
               f'<input name="f"><input name="name"><input name="back" value="{esc(here)}"></form>'
               f'<form id="fs-mkdir" method="post" action="/files/-/mkdir" hidden>'
               f'<input name="dir"><input name="name"><input name="back" value="{esc(here)}"></form>'
               if operate else ""))


def _search_box(q: str = "") -> str:
    return ('<form method="get" action="/files" class="fs-search" role="search">'
            f'<input type="search" name="q" value="{esc(q)}" placeholder="Search all files" '
            'aria-label="Search all files" autocomplete="off"></form>')


def _crumbs(rel: str) -> str:
    """Files / project / folder … - each a link but the last."""
    ps = rel.split("/")
    links = ['<a href="/files">Files</a>'] + [
        f'<a href="{file_url("/".join(ps[:i + 1]))}">{esc(p)}</a>' for i, p in enumerate(ps[:-1])]
    return f'<nav class="crumbs small muted" aria-label="Folder path">{" / ".join(links)} /</nav>'


def _files_foot() -> str:
    n, size = files.trash()
    return (f'<div class="dl-foot"><a class="btn-ghost" href="/files/-/trash">Trash ({n})</a></div>'
            if n else "")

FILES_HINT = ("Files you and Claude share, one folder per project in {root}: Claude leaves "
              "files for you there and finds there what you upload. A file opens on a page of its "
              "own - PDFs, images and text shown there, a PDF page by page; in the iPhone web app "
              "Share saves or sends it. Picked files and folders download as one ZIP; Send shares "
              "them from this device or downloads them as a ZIP, encrypted on request. A whole "
              "folder from an iPhone or iPad: compress it in the Files app (touch and hold, "
              "Compress) and upload the ZIP - unpacked it arrives as the folder. An upload of the "
              "same name replaces the file; the old one goes to the trash, as everything deleted "
              "here, from where Restore brings it back. Everyone who may look at Hutkeeper sees "
              "these files.")


def files_page(request: Request) -> HTMLResponse:
    """The project folders - or, with ?q=, the files that match."""
    login, role = who(request)
    if role is None:
        return denied(login)
    operate, q = auth.can_operate(role), request.query_params.get("q", "").strip()
    flash = flash_of(request)
    if q:
        es = files.search(q)
        here = "/files?q=" + quote(q)
        listing = (_table(es, operate, here, show_path=True) if es
                   else '<div class="empty">No matching files.</div>')
        body = (f'<div class="tablehead"><h1>Files</h1>{_search_box(q)}</div>{_selbar(operate, here)}'
                f'<p class="muted small">{len(es)} file(s) whose path holds “{esc(q)}”'
                f'{" - the newest " + str(files.SEARCH_MAX) if len(es) >= files.SEARCH_MAX else ""}.</p>'
                f'{listing}<p><a class="btn-ghost" href="/files">All folders</a></p>'
                + FILES_JS + SEND_HTML + SEND_JS)
        return page("Files", body, login, here="/files", flash=flash)
    fs = files.folders()
    rows = "".join(
        f'<tr><td class="title"><a href="{file_url(e.rel)}"><b>{esc(e.name)}/</b></a></td>'
        f'<td class="num" data-label="Files">{e.files}</td>'
        f'<td class="num" data-label="Size">{human_size(e.size)}</td>'
        f'<td class="small muted" data-label="Changed">{ago(e.modified)}</td>'
        '<td class="actions"><form method="post" action="/files/-/zip" class="inline browser-only">'
        f'<input type="hidden" name="f" value="{esc(e.rel)}">'
        '<button class="btn-ghost btn-sm">Download</button></form></td></tr>' for e in fs)
    listing = ('<div class="tablewrap"><table class="cards"><thead><tr><th>Project</th>'
               '<th class="num">Files</th><th class="num">Size</th><th>Changed</th><th></th></tr></thead>'
               f'<tbody>{rows}</tbody></table></div>' if fs else '<div class="empty">No files yet.</div>')
    signins = ('<p class="small"><a href="/signins">Sign-ins from outside</a></p>'
               if auth.may_outside(login) and not OUTSIDE.get() else "")
    body = (f'<div class="tablehead"><h1>Files</h1>{_search_box()}</div>'
            + (_upload_card() if operate and projects.project_names() else "")
            + live(listing + _files_foot()) + signins
            + f'<p class="hint">{esc(FILES_HINT.format(root=files.root()))}</p>'
            + (UPLOAD_JS if operate else ""))
    return page("Files", body, login, here="/files", flash=flash)


def _folder_page(request: Request, login: str | None, operate: bool, rel: str, d: Path) -> HTMLResponse:
    here = file_url(rel)
    es = files.listing(d)
    listing = (_table(es, operate, here) if es else '<div class="empty">This folder is empty.</div>')
    body = (f'{_crumbs(rel)}<div class="tablehead"><h1 class="viewname">{esc(d.name)}</h1>'
            f'{_search_box()}</div>{_selbar(operate, here)}'
            + (_upload_card(rel) if operate else "")
            + live(listing + _files_foot())
            + FILES_JS + SEND_HTML + SEND_JS + (UPLOAD_JS if operate else ""))
    return page(d.name, body, login, here="/files", flash=flash_of(request))


def file_or_folder(request: Request):
    login, role = who(request)
    if role is None:
        return denied(login)
    rel = request.path_params["path"].strip("/")
    p = files.resolve(rel)
    if p is None:
        return _not_found(login)
    if p.is_dir():
        return _folder_page(request, login, auth.can_operate(role), rel, p)
    if "view" in request.query_params:
        parent = rel.rsplit("/", 1)[0]
        return _viewer(login, p, p.name, parent, file_url(rel), file_url(parent),
                       "Back to " + parent.rsplit("/", 1)[-1], sendable=rel)
    return _serve(p, p.name, request)


async def files_upload(request: Request):
    """One file of an upload, its bytes as the body - streamed to its place,
    never all in memory. A ZIP is unpacked on request (?unzip=1)."""
    login, bad = guard(request)
    if bad:
        return JSONResponse({"ok": False, "msg": "Refused."}, status_code=403)
    q = request.query_params
    t, why = await run_in_threadpool(files.target, f'{q.get("dir", "")}/{q.get("path", "")}')
    if t is None:
        return JSONResponse({"ok": False, "msg": why}, status_code=400)
    length = request.headers.get("content-length", "")
    if not length.isdigit():  # every browser says it
        return JSONResponse({"ok": False, "msg": "An upload has to say how long it is."}, status_code=411)
    if not files.room_for(int(length)):
        return JSONResponse({"ok": False, "msg": "Not enough room on this machine's disk."}, status_code=507)
    try:
        with files.incoming(t) as f:
            async for chunk in request.stream():
                f.write(chunk)
    except ClientDisconnect:
        return Response(status_code=400)
    msg = ""
    if q.get("unzip") == "1" and t.suffix.lower() == ".zip":
        msg = await run_in_threadpool(files.unzip, t)
    return JSONResponse({"ok": True, "msg": msg})


async def files_zip(request: Request):
    """The picked files and folders as one zip - for every role, like a single
    download; with a password AES-256 encrypted (the "Send" dialog)."""
    login, role = who(request)
    if role is None:
        return denied(login)
    if not same_origin(request):
        return refused("This action did not come from a Hutkeeper page.", login)
    form = await request.form()
    picked = [str(v) for v in form.getlist("f")]
    items = await run_in_threadpool(files.zip_items, picked)
    back_to = _back_to(form.get("back"))
    if not items:
        return back(back_to, "Nothing to download there.")
    password = str(form.get("password") or "")
    if password and len(password) < files.MIN_PASSWORD:
        return back(back_to, f"The password needs at least {files.MIN_PASSWORD} characters.")
    if password and (why := await run_in_threadpool(files.no_encrypted_zip, items)):
        return back(back_to, why)
    if len(picked) == 1 and len(items) == 1 and not password and form.get("zip") != "1" \
            and files.resolve(picked[0]) == items[0][0]:  # one file, picked as such: no zip
        return RedirectResponse(file_url(picked[0]) + "?download=1", status_code=303)
    one = files.resolve(picked[0]) if len(picked) == 1 else None
    name = one.name if one is not None and one.is_dir() else f'files-{datetime.now():%Y%m%d-%H%M}'
    return StreamingResponse(files.zip_stream(items, password), media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.zip",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


async def files_delete(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    form = await request.form()
    ok, msg = await run_in_threadpool(files.delete, [str(v) for v in form.getlist("f")])
    return back(_back_to(form.get("back")), msg)


async def files_mkdir(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    form = await request.form()
    ok, msg = await run_in_threadpool(files.make_folder, str(form.get("dir", "")), str(form.get("name", "")))
    return back(_back_to(form.get("back")), msg)


async def files_rename(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    form = await request.form()
    ok, msg = await run_in_threadpool(files.rename, str(form.get("f", "")), str(form.get("name", "")))
    return back(_back_to(form.get("back")), msg)


def _serve(p: Path, name: str, request: Request) -> Response:
    if "page" in request.query_params:
        return _pdf_page(p, request.query_params["page"])
    media = files.INLINE.get(p.suffix.lower())
    inline = media is not None and "download" not in request.query_params
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"}
    if media != "application/pdf":  # browsers refuse to show a PDF in a sandbox
        headers["Content-Security-Policy"] = "sandbox"
    return FileResponse(p, media_type=media or "application/octet-stream", filename=name,
                        content_disposition_type="inline" if inline else "attachment",
                        headers=headers)


_drawing = CapacityLimiter(2)  # a Pi: two pages drawn at a time


class _PdfPage(Response):
    """Waits for its turn without holding a thread: every other page needs one."""

    def __init__(self, p: Path, n: int) -> None:
        super().__init__()
        self.p, self.n = p, n

    async def __call__(self, scope, receive, send) -> None:
        png = await to_thread.run_sync(files.pdf_page_png, self.p, self.n, limiter=_drawing)
        page = _NO_PAGE if png is None else Response(png, media_type="image/png", headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=86400"})
        await page(scope, receive, send)


_NO_PAGE = Response("No such page.", status_code=404, media_type="text/plain")


def _pdf_page(p: Path, n: str) -> Response:
    ok = p.suffix.lower() == ".pdf" and n.isascii() and n.isdigit() and 0 < int(n[:9]) <= files.MAX_PAGES
    return _PdfPage(p, int(n)) if ok else _NO_PAGE


# The iPhone web app shows a file opened on its own (a PDF, an image) with no
# way back, also one that downloads - so a file opens in this page of
# Hutkeeper, a PDF as one image per page. In the web app "Open" and
# "Download" (.browser-only) give way to "Share": the iOS share sheet saves,
# prints or sends the file without leaving the page. Share needs the file at
# hand when tapped, so the page fetches it beforehand - up to SHARE_MAX.
SHARE_JS = """<script>
(() => {
  const share = document.getElementById('share'), dl = document.getElementById('dl');
  if (!share || !document.documentElement.classList.contains('standalone') || !navigator.canShare) return;
  fetch(share.dataset.url, {credentials: 'same-origin'}).then(r => r.ok ? r.blob() : null).then(b => {
    const file = b && new File([b], share.dataset.name, {type: b.type});
    if (!file || !navigator.canShare({files: [file]})) return;
    share.onclick = () => navigator.share({files: [file]}).catch(() => {});
    share.hidden = false;
    dl.hidden = true;
  }).catch(() => {});
})();
</script>"""


def _viewer(login: str | None, p: Path, name: str, folder: str, url: str,
            back_to: str, back_label: str, sendable: str = "") -> HTMLResponse:
    """sendable: the file's path for "Send…" - none for one in the trash."""
    st = p.stat()
    media = files.INLINE.get(p.suffix.lower())
    if media == "application/pdf":
        total, pages = files.pdf_pages(p)
        imgs = "".join(f'<img class="page" src="{url}?page={i}&amp;v={st.st_mtime:.0f}" '
                       f'width="{w:.0f}" height="{h:.0f}" loading="lazy" alt="Page {i}">'
                       for i, (w, h) in enumerate(pages, 1))
        content = (f'<div class="pages">{imgs}</div>' if pages else
                   '<div class="empty">This PDF cannot be shown here.</div>')
        if total > len(pages) > 0:
            content += f'<p class="hint">The first {len(pages)} of {total} pages.</p>'
    elif media and media.startswith("image/"):
        content = f'<div class="pages"><img class="page" src="{url}" alt="{esc(name)}"></div>'
    elif media:
        text, more = files.text_head(p)
        content = f'<pre class="viewtext">{esc(text)}</pre>' + (
            '<p class="hint">Only the beginning of the file.</p>' if more else "")
    else:
        content = f'<div class="empty">No preview for {esc(p.suffix or "this file")}.</div>'
    opens = (f'<a class="btn-ghost browser-only" href="{url}" target="_blank" rel="noopener">Open</a>'
             if media else "")
    share = (f'<button id="share" class="btn" data-url="{url}" data-name="{esc(name)}" hidden>Share</button>'
             f'{SHARE_JS}' if st.st_size <= SHARE_MAX else "")
    send = (f'<button type="button" class="btn-ghost" data-send-one="{esc(sendable)}" '
            f'data-size="{st.st_size}">Send…</button>' if sendable else "")
    body = (f'<div class="tablehead"><h1 class="viewname">{esc(name)}</h1>'
            f'<div class="actions"><a class="btn-ghost" href="{back_to}">{esc(back_label)}</a>{opens}'
            f'<a id="dl" class="btn" href="{url}?download=1">Download</a>{share}{send}</div></div>'
            f'<p class="muted small">{esc(folder)} · {human_size(st.st_size)}</p>{content}'
            + (SEND_HTML + SEND_JS if sendable else ""))
    return page(name, body, login, here="/files")


def _not_found(login: str | None, back_to: str = "/files") -> HTMLResponse:
    return page("Not found", '<div class="card narrow"><h1>Not found</h1><p>No such file or folder.</p>'
                f'<p><a href="{back_to}">Back</a></p></div>', login, 404, "/files")


# --- files trash: see what was deleted, bring it back --------------------------------

def trash_item_url(t: files.Trashed) -> str:
    return f"/files/-/trash/{quote(t.project)}/{quote(t.stamp)}"


def files_trash_page(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    items, operate = files.trashed(), auth.can_operate(role)
    rows = "".join(
        '<tr><td class="title">' + (
            f'<b>{esc(t.name)}/</b><div class="small muted">{t.files} file(s)</div>' if t.is_dir else
            f'<a href="{trash_item_url(t)}?view">{esc(t.name)}</a>') + '</td>'
        f'<td data-label="From">{esc("/".join(x for x in (t.project, t.origin) if x))}</td>'
        f'<td class="num" data-label="Size">{human_size(t.size)}</td>'
        f'<td class="small muted" data-label="Deleted">{ago(t.deleted)}</td>'
        '<td class="actions"><div class="rowbtns">'
        + ("" if t.is_dir else f'<a class="btn-ghost btn-sm browser-only" '
           f'href="{trash_item_url(t)}?download=1">Download</a>')
        + (f'<form method="post" action="/files/-/restore" class="inline">'
           f'<input type="hidden" name="project" value="{esc(t.project)}">'
           f'<input type="hidden" name="stamp" value="{esc(t.stamp)}">'
           '<button class="btn-ghost btn-sm">Restore</button></form>' if operate else "")
        + '</div></td></tr>' for t in items)
    table = ('<div class="tablewrap"><table class="cards"><thead><tr><th>Name</th><th>From</th>'
             f'<th class="num">Size</th><th>Deleted</th><th></th></tr></thead><tbody>{rows}</tbody>'
             '</table></div>' if items else '<div class="empty">The trash is empty.</div>')
    n, size = len(items), sum(t.size for t in items)
    empty = ('<form method="post" action="/files/-/empty" class="inline" '
             f'{confirm_attr(f"Delete {n} item(s) in the trash for good? This cannot be undone.")}>'
             f'<button class="danger">Empty trash</button></form>') if operate and n else ""
    body = (f'<div class="tablehead"><h1>Files trash</h1><div class="actions">'
            f'<a class="btn-ghost" href="/files">Back to files</a>{empty}</div></div>{table}'
            f'<p class="hint">{esc(files.trash_dir())} · {human_size(size)}. Restore puts a file or '
            'folder back where it was; if something of that name is there again, the restored one '
            'gets -restored in its name. Empty trash deletes for good.</p>')
    return page("Files trash", body, login, here="/files", flash=flash_of(request))


def files_trashed(request: Request):
    login, role = who(request)
    if role is None:
        return denied(login)
    project, stamp = request.path_params["project"], request.path_params["stamp"]
    p = files.trash_item(project, stamp)
    if p is None or p.is_dir():
        return _not_found(login, "/files/-/trash")
    url = f"/files/-/trash/{quote(project)}/{quote(stamp)}"
    if "view" in request.query_params:
        return _viewer(login, p, p.name, f"{project} · in the trash", url, "/files/-/trash", "Back to trash")
    return _serve(p, p.name, request)


async def files_restore(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    form = await request.form()
    ok, msg = await run_in_threadpool(files.restore, str(form.get("project", "")),
                                      str(form.get("stamp", "")))
    return back("/files/-/trash", msg)


async def files_empty(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(files.empty_trash)
    return back("/files/-/trash", msg)
