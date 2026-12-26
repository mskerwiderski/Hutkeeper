"""New project, trusting a folder, deleting a project and the trash."""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from .. import auth, manage, projects, transcripts
from .base import (
    ago, back, confirm_attr, denied, esc, guard, human_size, machine_mode_text, mode_options,
    operator_page, page, refused, who)

TRUST_TEXT = ("Sessions started here can read, edit and execute files, and this folder's "
              "project settings (hooks, MCP servers, permission rules) apply to them.")


# --- new project --------------------------------------------------------------

def new_form(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    if not auth.can_operate(role):
        return refused("Your login may only look, not change anything.", login)
    user = manage.github_user()  # "": no GitHub CLI signed in here
    repos = "".join(f'<option value="{esc(r)}">' for r in manage.github_repos())
    github = f"""<label class="checkbox"><input type="radio" name="kind" value="clone" checked>
 Clone the GitHub repo {esc(user)}/&lt;name&gt; <span class="hint-inline">(the name field suggests yours)</span></label>
<label class="checkbox"><input type="radio" name="kind" value="github">
 New private GitHub repo, then clone it</label>""" if user else ""
    body = f"""<h1>New project</h1>
<form method="post" action="/new" class="card narrow stack">
<label>Name<input name="name" list="repos" required autocomplete="off"
 pattern="[A-Za-z0-9][A-Za-z0-9._\\-]*" placeholder="MyNewApp"></label>
<datalist id="repos">{repos}</datalist>
<fieldset class="choices"><legend>Start from</legend>
{github}
<label class="checkbox"><input type="radio" name="kind" value="url">
 Clone the address below</label>
<label class="checkbox"><input type="radio" name="kind" value="empty"{"" if user else " checked"}>
 Empty folder with git</label></fieldset>
<label>Address to clone<input name="url" autocomplete="off" autocapitalize="off" spellcheck="false"
 placeholder="https://example.com/someone/project.git"></label>
<label>New sessions start in<select name="mode">{mode_options("auto")}</select>
<span class="hint-inline">{machine_mode_text()} Can be changed later in the project list.</span></label>
<p class="hint">Next Claude asks once whether to trust the folder - you answer it on the
following page, then Remote Control starts.</p>
<div class="actions"><a class="btn-ghost" href="/">Cancel</a><button>Create</button></div>
</form>"""
    return page("New project", body, login)


async def new_create(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    form = await request.form()
    name, kind = str(form.get("name", "")).strip(), str(form.get("kind", ""))
    ok, msg = await run_in_threadpool(manage.create, name, kind, str(form.get("mode", "auto")),
                                      str(form.get("url", "")))
    return back(f"/project/{name}/trust" if ok else "/new", msg)

TRUST_JS = """<script>
RC.page(signal => {
  const box = document.getElementById('term'), name = box.dataset.name;
  const state = document.getElementById('term-state');
  async function poll() {
    try {
      const r = await fetch(`/project/${name}/trust/screen`, {credentials: 'same-origin'});
      const d = await r.json();
      box.textContent = d.screen || (d.running ? '' : '(not running)');
      state.textContent = d.trusted ? 'trusted' : 'not trusted yet';
      state.className = 'badge ' + (d.trusted ? 'ok' : 'muted');
      document.getElementById('finish').disabled = !d.ready;
    } catch (e) { /* keep the last screen */ }
  }
  document.querySelectorAll('[data-key]').forEach(b => b.addEventListener('click', async () => {
    const body = new URLSearchParams({key: b.dataset.key});
    await fetch(`/project/${name}/trust/key`, {method: 'POST', body, credentials: 'same-origin'});
    setTimeout(poll, 300);
  }));
  poll(); RC.every(1000, poll);
});
</script>"""


def trust_page(request: Request) -> HTMLResponse:
    """Claude asks once per folder whether to trust it - in a terminal, answered
    by a person. The page shows that terminal; the owner presses the keys."""
    login, bad = operator_page(request)
    if bad:
        return bad
    name = request.path_params["name"]
    if not projects.valid_name(name) or not (projects.root() / name).is_dir():
        return back("/", "No such project.")
    r = projects.remote_state(name)
    flash = request.query_params.get("msg", "")
    if r.active:
        body = (f'<h1>Trust {esc(name)}</h1><div class="card narrow"><p><span class="badge ok">'
                f'trusted</span> Remote Control for {esc(name)} is running.</p>'
                '<div class="actions"><a class="btn" href="/">Done</a></div></div>')
        return page(f"Trust {name}", body, login, flash=flash)
    if not manage.setup_running(name):
        intro = ('<span class="badge ok">trusted</span> Claude trusts this folder already. '
                 if r.trusted else "")
        body = f"""<h1>Trust {esc(name)}</h1><div class="card narrow">
<p>{intro}{esc(TRUST_TEXT)}</p>
<p>Claude asks this once per folder, in a terminal, and wants a person to answer it.
Start the terminal here and press the answers yourself.</p>
<div class="actions"><a class="btn-ghost" href="/">Later</a>
<form method="post" action="/project/{esc(name)}/trust/start" class="inline">
<button>Open terminal</button></form></div></div>"""
        return page(f"Trust {name}", body, login, flash=flash)
    keys = "".join(f'<button type="button" class="btn-ghost" data-key="{k}">{label}</button>'
                   for k, label in (("up", "↑"), ("down", "↓"), ("enter", "Enter"),
                                    ("y", "y"), ("n", "n"), ("1", "1"), ("2", "2")))
    body = f"""<div class="tablehead"><h1>Trust {esc(name)}</h1>
<span id="term-state" class="badge muted">…</span></div>
<pre class="term" id="term" data-name="{esc(name)}"></pre>
<div class="keys">{keys}</div>
<ol class="setup"><li>Trust the folder: <b>↓</b> to "Yes, I trust this folder", then <b>Enter</b></li>
<li>Spawn mode: <b>1</b> (same-dir)</li>
<li>When it shows <b>Ready</b>: <b>Finish</b> - ends it with Ctrl-C and starts Remote Control.</li></ol>
<div class="actions">
<form method="post" action="/project/{esc(name)}/trust/cancel" class="inline">
<button class="btn-ghost">Cancel</button></form>
<form method="post" action="/project/{esc(name)}/trust/finish" class="inline">
<button id="finish" disabled>Finish</button></form></div>
<p class="hint">Each key goes to Claude only when you click it. The terminal ends by itself
after {manage.SETUP_MAX // 60} minutes.</p>{TRUST_JS}"""
    return page(f"Trust {name}", body, login, flash=flash)


def trust_screen(request: Request) -> JSONResponse:
    login, role = who(request)
    if not auth.can_operate(role):
        return JSONResponse({"error": "no access"}, status_code=403)
    name = request.path_params["name"]
    return JSONResponse({
        "running": manage.setup_running(name),
        "screen": manage.setup_screen(name),
        "trusted": str(projects.root() / name) in projects.trusted_dirs(),
        "ready": str(projects.root() / name) in projects.set_up_dirs(),
    })


async def trust_key(request: Request):
    login, bad = guard(request)
    if bad:
        return JSONResponse({"error": "refused"}, status_code=403)
    key = str((await request.form()).get("key", ""))
    ok, msg = await run_in_threadpool(manage.setup_key, request.path_params["name"], key)
    return JSONResponse({"ok": ok, "msg": msg}, status_code=200 if ok else 400)


async def trust_start(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    ok, msg = await run_in_threadpool(manage.setup_start, name)
    return back(f"/project/{name}/trust", "" if ok else msg)


async def trust_finish(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    ok, msg = await run_in_threadpool(manage.setup_finish, name)
    return back("/" if ok else f"/project/{name}/trust", msg)


async def trust_cancel(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    ok, msg = await run_in_threadpool(manage.setup_cancel, name)
    return back("/", f"{name}: {msg}")


# --- delete, trash ------------------------------------------------------------

def delete_form(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    if not auth.can_operate(role):
        return refused("Your login may only look, not change anything.", login)
    name = request.path_params["name"]
    if not projects.valid_name(name) or not (projects.root() / name).is_dir():
        return back("/", "No such project.")
    p = projects.project(name)
    loss = manage.unsaved_work(p.git)
    warn = ("<div class=\"flash flash-error\"><b>Unsaved work - it would only be in the trash:</b>"
            "<ul>" + "".join(f"<li>{esc(w)}</li>" for w in loss) + "</ul></div>"
            '<label class="checkbox"><input type="checkbox" name="accept_loss" value="1" required>'
            " Delete anyway</label>") if loss else (
            '<p class="muted">Everything is committed and pushed - GitHub has it all.</p>')
    n = p.remote.used + len(p.remote.resumed)
    sessions = f'<p class="error">{n} session(s) running - they will end.</p>' if n else ""
    body = f"""<h1>Delete {esc(name)}</h1>
<form method="post" action="/project/{esc(name)}/delete" class="card narrow stack">
<p>The folder moves to <span class="mono">{esc(manage.TRASH)}</span>, Remote Control is
switched off. The GitHub repo stays. From the trash you can restore it.</p>
{sessions}{warn}
<label>Type <b>{esc(name)}</b> to confirm<input name="confirm" required autocomplete="off"></label>
<div class="actions"><a class="btn-ghost" href="/">Cancel</a>
<button class="danger">Delete</button></div></form>"""
    return page(f"Delete {name}", body, login)


async def delete(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    form = await request.form()
    ok, msg = await run_in_threadpool(manage.delete, name, str(form.get("confirm", "")),
                                      bool(form.get("accept_loss")))
    return back("/" if ok else f"/project/{name}/delete", msg)


def trash_page(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    if not auth.can_operate(role):
        return refused("Your login may only look, not change anything.", login)
    items = manage.trash()
    rows = "".join(
        f'<tr><td><b>{esc(t.name)}</b></td><td class="small muted">{ago(t.deleted)}</td>'
        f'<td class="num">{human_size(t.size)}</td><td class="actions">'
        f'<form method="post" action="/trash/restore" class="inline">'
        f'<input type="hidden" name="entry" value="{esc(t.entry)}">'
        f'<button class="btn-ghost btn-sm">Restore</button></form></td></tr>' for t in items)
    total = sum(t.size for t in items)
    sessions = transcripts.all_in_trash()
    what = " and ".join(x for x in (f"{len(items)} project folder(s)" if items else "",
                                    f"{sessions} session(s)" if sessions else "") if x)
    empty = (f'<form method="post" action="/trash/empty" class="inline" '
             f'{confirm_attr(f"Delete {what} for good? This cannot be undone.")}>'
             '<button class="danger">Empty trash</button></form>') if what else ""
    table = ('<div class="tablewrap"><table><thead><tr><th>Project</th><th>Deleted</th>'
             f'<th class="num">Size</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>'
             if items else '<div class="empty">No project folders in the trash.</div>')
    body = (f'<div class="tablehead"><h1>Trash</h1><div class="actions">'
            f'<a class="btn-ghost" href="/">Back to projects</a>{empty}</div></div>{table}'
            f'<p class="hint">{esc(projects.root() / manage.TRASH)} · {human_size(total)}. '
            'Restored projects come back with Remote Control off. Empty trash removes the '
            'project folders and the deleted sessions below for good.</p>' + _trashed_sessions())
    return page("Trash", body, login, flash=request.query_params.get("msg", ""))


def _trashed_sessions() -> str:
    """Sessions deleted on a project's Sessions page - their trash is its own."""
    items = transcripts.trashed()
    orphans = transcripts.all_in_trash() - sum(n for _, n, _ in items)
    if not items and not orphans:
        return ""
    rows = "".join(
        f'<tr><td class="title"><a href="/project/{esc(name)}/sessions"><b>{esc(name)}</b></a></td>'
        f'<td class="num" data-label="Sessions">{n}</td>'
        f'<td class="num" data-label="Size">{human_size(size)}</td><td class="actions">'
        f'<form method="post" action="/project/{esc(name)}/sessions/empty" class="inline" '
        f'{confirm_attr(f"Delete {n} session(s) of {name} for good? This cannot be undone.")}>'
        '<input type="hidden" name="from" value="trash">'
        '<button class="btn-ghost btn-sm">Empty</button></form></td></tr>' for name, n, size in items)
    if orphans:  # their project is gone - only Empty trash at the top removes them
        rows += (f'<tr><td class="title muted">Projects no longer there</td>'
                 f'<td class="num" data-label="Sessions">{orphans}</td><td class="num"></td>'
                 '<td class="actions small muted">Empty trash</td></tr>')
    return ('<h2>Deleted sessions</h2><div class="tablewrap"><table class="cards"><thead><tr>'
            '<th>Project</th><th class="num">Sessions</th><th class="num">Size</th><th></th></tr>'
            f'</thead><tbody>{rows}</tbody></table></div>'
            f'<p class="hint">Deleted on a project\'s Sessions page, they wait in '
            f'{esc(transcripts.trash_root())}; Empty removes them for good.</p>')


async def trash_restore(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    entry = str((await request.form()).get("entry", ""))
    ok, msg = await run_in_threadpool(manage.restore, entry)
    return back("/" if ok else "/trash", msg)


async def trash_empty(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    folders = len(manage.trash())  # the whole trash: project folders and deleted sessions
    await run_in_threadpool(manage.empty_trash)
    n = await run_in_threadpool(transcripts.empty_all)
    return back("/trash", f"Trash emptied ({folders} folder(s) and {n} session(s) deleted for good).")
