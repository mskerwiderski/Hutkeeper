"""A project's stored sessions: look at them, delete, restore, activate."""

import dataclasses

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse

from .. import projects, transcripts
from .base import ago, back, confirm_attr, esc, guard, human_size, operator_page, page


# --- a project's stored sessions: look at them, delete them ---------------------

def sessions_page(request: Request) -> HTMLResponse:
    """A project's sessions as the app sees them: active (running, or coming back),
    archived, deleted (the trash) - see projects.sync_sessions. Claude keeps them all on
    this machine. Operators only: the first lines may be private."""
    login, bad = operator_page(request)
    if bad:
        return bad
    name = request.path_params["name"]
    if not projects.valid_name(name) or not (projects.root() / name).is_dir():
        return back("/", "No such project.")
    ss, states = transcripts.stored(name), projects.session_states(name)
    titles = projects.session_titles(name)  # as the app names them
    ss = [dataclasses.replace(s, title=titles[s.id]) if s.id in titles else s for s in ss]
    active = [s for s in ss if s.running or states.get(s.id) == "active"]
    archived = [s for s in ss if not (s.running or states.get(s.id) == "active")]

    def row(s: transcripts.Stored, pick: bool, extra: str = "") -> str:
        box = (f'<input type="checkbox" class="pick" name="id" value="{esc(s.id)}" '
               f'aria-label="Select {esc(s.title[:60])}">' if pick else "")
        return (f'<tr><td class="pick">{box}</td>'
                f'<td class="title"><a class="sessiontitle" href="/project/{esc(name)}/sessions/{esc(s.id)}" '
                f'title="{esc(s.title)}">{esc(s.title)}</a><div class="small muted mono">{esc(s.id[:8])}</div></td>'
                f'<td class="small muted" data-label="Last used">{ago(s.modified)}</td>'
                f'<td class="num" data-label="Size">{human_size(s.size)}</td><td class="actions">{extra}</td></tr>')

    def table(rows: str, pick_all: bool) -> str:
        return ('<div class="tablewrap"><table class="cards"><thead><tr><th class="pick">'
                + ('<input type="checkbox" class="pick-all" aria-label="Select all" '
                   "onchange=\"this.form.querySelectorAll('input.pick').forEach(b => b.checked = this.checked)\">"
                   if pick_all else "") +
                '</th><th>Session</th><th>Last used</th><th class="num">Size</th><th></th></tr></thead>'
                f'<tbody>{rows}</tbody></table></div>')

    def badge(s: transcripts.Stored) -> str:
        return ('<span class="badge ok">running</span>' if s.running else
                '<span class="badge warn" title="Active in the app: Hutkeeper brings it back">'
                'comes back</span>')

    on = ("".join(row(s, False, badge(s)) for s in active) if active else "")
    act_html = (f'<h2>Active ({len(active)})</h2>' + (
        f'<form>{table(on, False)}</form>' if active else
        '<div class="empty">No active session - start one in the app.</div>'))
    activate = '<button class="btn-ghost btn-sm" name="activate" value="{}" formaction="/project/{}/sessions/activate" ' \
               'title="Resume it - the app takes it out of the archive too">Activate</button>'
    arch_rows = "".join(row(s, True, activate.format(esc(s.id), esc(name))) for s in archived)
    arch_html = (f'<h2>Archive ({len(archived)})</h2>' + (
        f'<form method="post" action="/project/{esc(name)}/sessions/delete">{table(arch_rows, True)}'
        '<div class="dl-foot"><button class="btn-ghost" '
        + confirm_attr("Delete the selected sessions? They move to the trash.") +
        '>Delete selected</button></div></form>' if archived else
        '<div class="empty">Nothing archived.</div>'))
    body = (f'<div class="tablehead"><h1>Sessions of {esc(name)}</h1><div class="actions">'
            f'<a class="btn-ghost" href="/">Back to projects</a></div></div>{act_html}{arch_html}'
            + _sessions_trash(name) +
            '<p class="hint">As in the app: archived there, a session is archived here and never comes '
            'back by itself - <b>Activate</b> resumes it, and the app takes it out of the archive too. '
            'Deleted in the app, it moves to the trash. After a restart, an outage or a reboot the active '
            'ones come back, in their same session of the app. A title opens what was said. Claude keeps '
            'every session on this machine and removes it by itself after 30 days; deleted here, a session moves to '
            f'{esc(transcripts.trash_dir(name))}, from where Restore brings it back to the archive; Empty '
            "trash removes it for good. The project's memory stays.</p>")
    return page(f"Sessions of {name}", body, login, flash=request.query_params.get("msg", ""))


def _sessions_trash(name: str) -> str:
    ts = transcripts.in_trash(name)
    if not ts:
        return ""
    rows = "".join(
        f'<tr><td class="title"><a class="sessiontitle" href="/project/{esc(name)}/sessions/{esc(t.id)}'
        f'?trash={esc(t.stamp)}" title="{esc(t.title)}">{esc(t.title)}</a>'
        f'<div class="small muted mono">{esc(t.id[:8])}</div></td>'
        f'<td class="small muted" data-label="Deleted">{ago(t.deleted)}</td>'
        f'<td class="num" data-label="Size">{human_size(t.size)}</td><td class="actions">'
        f'{_restore_session(name, t.stamp, t.id)}</td></tr>' for t in ts)
    size = sum(t.size for t in ts)
    empty = (f'<form method="post" action="/project/{esc(name)}/sessions/empty" class="inline" '
             f'{confirm_attr(f"Delete {len(ts)} session(s) in the trash for good? This cannot be undone.")}>'
             f'<button class="btn-ghost">Empty trash ({len(ts)} · {human_size(size)})</button></form>')
    return ('<h2>Trash</h2><div class="tablewrap"><table class="cards"><thead><tr><th>Session</th>'
            '<th>Deleted</th><th class="num">Size</th><th></th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div><div class="dl-foot">{empty}</div>')


def _restore_session(name: str, stamp: str, sid: str, css: str = "btn-ghost btn-sm") -> str:
    return (f'<form method="post" action="/project/{esc(name)}/sessions/restore" class="inline">'
            f'<input type="hidden" name="stamp" value="{esc(stamp)}">'
            f'<input type="hidden" name="id" value="{esc(sid)}">'
            f'<button class="{css}">Restore</button></form>')


def session_view(request: Request) -> HTMLResponse:
    """What was said in one session - kept or in the trash (?trash=<its folder>)."""
    login, bad = operator_page(request)
    if bad:
        return bad
    name, sid = request.path_params["name"], request.path_params["sid"]
    stamp = request.query_params.get("trash", "")
    f = transcripts.trash_file(name, stamp, sid) if stamp else transcripts.stored_file(name, sid)
    if f is None:
        return back(f"/project/{name}/sessions", "No such session.")
    ms = transcripts.messages(f)
    items = "".join(
        f'<div class="msg {m.role}"><div class="small muted msg-who">{"You" if m.role == "you" else "Claude"}'
        + (f' · {m.when.astimezone().strftime("%-d %b %Y, %H:%M")}' if m.when else "") + '</div>'
        f'<div class="msg-text">{esc(m.text)}</div></div>' for m in ms)
    restore = _restore_session(name, stamp, sid, "btn") if stamp else ""
    title = (None if stamp else projects.session_titles(name).get(sid)) or transcripts.title(f)
    body = (f'<div class="tablehead"><h1 class="viewname sessiontitle">{esc(title)}</h1>'
            f'<div class="actions"><a class="btn-ghost" href="/project/{esc(name)}/sessions">'
            f'Back to sessions</a>{restore}</div></div>'
            f'<p class="muted small">{esc(name)} · <span class="mono">{esc(sid)}</span> · '
            f'{len(ms)} message(s){" · in the trash" if stamp else ""}</p>'
            + (f'<div class="msgs">{items}</div>' if ms else '<div class="empty">Nothing was said.</div>'))
    return page(title[:60], body, login)


async def sessions_restore(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    form = await request.form()
    ok, msg = await run_in_threadpool(transcripts.restore, name, str(form.get("stamp", "")),
                                      str(form.get("id", "")))
    return back(f"/project/{name}/sessions", msg)


async def sessions_activate(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    sid = str((await request.form()).get("activate", ""))
    ok, msg = await run_in_threadpool(projects.activate, name, sid)
    return back(f"/project/{name}/sessions", msg)


async def sessions_delete(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    ids = [str(v) for v in (await request.form()).getlist("id")]
    ok, msg = await run_in_threadpool(transcripts.delete, name, ids)
    return back(f"/project/{name}/sessions", msg)


async def sessions_delete_all(request: Request):
    """From the overview: every stored session of the picked projects."""
    login, bad = guard(request)
    if bad:
        return bad
    names = [str(v) for v in (await request.form()).getlist("project")]
    ok, msg = await run_in_threadpool(transcripts.delete_all, names)
    return back("/", msg)


async def sessions_empty(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    ok, msg = await run_in_threadpool(transcripts.empty_trash, name)
    from_trash = (await request.form()).get("from") == "trash"
    return back("/trash" if from_trash else f"/project/{name}/sessions", msg)
