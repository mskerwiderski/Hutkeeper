"""Files from outside: sign-ins to allow, and the node (owner only)."""

import time
from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse

from .. import auth, config, outside
from .base import (
    ago, back, confirm_attr, denied, esc, guard, live, owner_page, page, refused, same_origin, who)


def _when(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc)


def _sessions_table(ss: list[outside.Session], action: str, show_login: bool) -> str:
    """Browsers signed in from outside, each with End; End all below."""
    now = time.time()
    rows = "".join(
        '<tr><td class="title">' + (f'<b>{esc(x.login)}</b><div class="small">{esc(x.ip) or "–"}</div>'
                                     if show_login else esc(x.ip) or "–")
        + f'<div class="small muted">{esc(x.agent)}</div></td>'
        f'<td class="small muted" data-label="Since">{ago(_when(x.created))}</td>'
        f'<td class="small muted" data-label="Last seen">{ago(_when(x.seen))}</td>'
        f'<td class="small muted" data-label="Ends">in {max(0, int((x.expires - now) // 3600))} h '
        f'{max(0, int((x.expires - now) % 3600 // 60))} min</td>'
        f'<td class="actions"><form method="post" action="{action}" class="inline">'
        f'<input type="hidden" name="id" value="{esc(x.id)}"><button class="btn-ghost btn-sm">End</button>'
        '</form></td></tr>' for x in ss)
    return (f'<div class="tablewrap"><table class="cards"><thead><tr><th>{"Who" if show_login else "Browser"}</th>'
            f'<th>Since</th><th>Last seen</th><th>Ends</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<div class="dl-foot"><form method="post" action="{action}" class="inline">'
            '<input type="hidden" name="all" value="1"><button class="btn-ghost">End all</button></form></div>'
            if ss else '<div class="empty">No browser is signed in from outside.</div>')


def _signins_lists(login: str) -> str:
    ws = outside.waiting(login)
    rows = "".join(
        f'<tr><td class="title"><b class="mono code">{esc(w.code)}</b></td>'
        f'<td data-label="From">{esc(w.ip) or "–"}<div class="small muted">{esc(w.agent)}</div></td>'
        f'<td class="small muted" data-label="Asked">{ago(_when(w.created))}</td>'
        '<td class="actions"><div class="rowbtns">'
        f'<form method="post" action="/signins/allow" class="inline"><input type="hidden" name="id" '
        f'value="{esc(w.id)}"><button class="btn-sm">Allow</button></form>'
        f'<form method="post" action="/signins/deny" class="inline"><input type="hidden" name="id" '
        f'value="{esc(w.id)}"><button class="btn-ghost btn-sm">Deny</button></form></div></td></tr>' for w in ws)
    waiting = ('<div class="tablewrap"><table class="cards"><thead><tr><th>Code</th><th>From</th><th>Asked</th>'
               f'<th></th></tr></thead><tbody>{rows}</tbody></table></div>' if ws else
               '<div class="empty">No browser waits to sign in as you.</div>')
    return (f'<h2>Waiting to sign in</h2>{waiting}<h2>Signed in</h2>'
            + _sessions_table(outside.sessions(login), "/signins/end", show_login=False))


def signins_page(request: Request) -> HTMLResponse:
    """A login's own sign-ins from outside: allow or deny them, end them."""
    login, role = who(request)
    if role is None:
        return denied(login)
    if not auth.may_outside(login):
        return refused("Your login may not sign in from outside - the owner allows it under Admin.", login)
    n = outside.node()
    url = f"https://{n.name}" if n.name else f"https://{config.outside_host()}.<tailnet>.ts.net"
    state = "" if n.on else (
        '<div class="flash flash-error">Files from outside is switched off - the owner switches it on '
        'under Admin.</div>')
    body = ('<div class="tablehead"><h1>Sign-ins from outside</h1><div class="actions">'
            '<a class="btn-ghost" href="/files">Back to files</a></div></div>' + state
            + live(_signins_lists(login))
            + f'<p class="hint">A computer without Tailscale opens {esc(url)}, names your login and '
            'shows a code. Allow it here only if it is the code '
            'on your own screen - only you see requests to be you. That browser then uses Files as you, '
            f'with your role, until it closes, {outside.SESSION_HOURS} h at the latest, or you end it here.</p>')
    return page("Sign-ins from outside", body, login, here="/files", banner=False,
                flash=request.query_params.get("msg", ""))


async def _signin_action(request: Request) -> tuple[str | None, object, HTMLResponse | None]:
    """Any login with access answers its own requests - from our own page."""
    login, role = who(request)
    if role is None:
        return login, None, denied(login)
    if not same_origin(request):
        return login, None, refused("This action did not come from a Hutkeeper page.", login)
    return login, await request.form(), None


async def signins_answer(request: Request):
    login, form, bad = await _signin_action(request)
    if bad:
        return bad
    allow = request.url.path.endswith("/allow")
    ok = await run_in_threadpool(outside.answer, str(form.get("id", "")), allow, login)
    msg = ("Allowed - that browser is in now." if allow else "Denied.") if ok else "That request is gone."
    return back("/signins", msg)


async def signins_end(request: Request):
    login, form, bad = await _signin_action(request)
    if bad:
        return bad
    if form.get("all") == "1":
        ok = await run_in_threadpool(lambda: outside.end(of=login))
    else:
        ok = await run_in_threadpool(lambda: outside.end(str(form.get("id", "")), of=login))
    return back("/signins", "Signed out." if ok else "No such session.")


def outside_page(request: Request) -> HTMLResponse:
    login, bad = owner_page(request)
    if bad:
        return bad
    n = outside.node()
    url = f"https://{n.name}" if n.name else ""
    if not n.on:
        state = '<span class="badge muted">off</span>'
    elif n.state == "Running" and n.funnel:
        state = '<span class="badge ok">on the internet</span>'
    elif n.state == "Running":
        state = '<span class="badge warn">no Funnel yet</span>'
    elif n.state:
        state = f'<span class="badge warn">{esc(n.state)}</span>'
    else:
        state = '<span class="badge warn">starting</span>'
    switch = (f'<form method="post" action="/outside/switch" class="inline" '
              f'{confirm_attr("Switch Files from outside off? Every browser out there is signed out.")}>'
              '<input type="hidden" name="on" value="0"><button class="btn-ghost">Switch off</button></form>'
              if n.on else '<form method="post" action="/outside/switch" class="inline">'
              '<input type="hidden" name="on" value="1"><button>Switch on</button></form>')
    setup = ""
    if n.on and n.state == "NeedsLogin":
        setup = """<form method="post" action="/outside/connect" class="card narrow stack">
<h2 class="first">Connect the node</h2>
<p>Once: Tailscale admin console → Settings → Keys → Generate auth key - not reusable, not
ephemeral, tag <span class="mono">tag:funnel</span>. Paste it here; it is used once and kept nowhere.</p>
<label>Auth key<input name="key" type="password" required autocomplete="off" spellcheck="false"
 placeholder="tskey-auth-…"></label>
<div class="actions"><button>Connect</button></div></form>"""
    elif n.on and n.state == "Running" and not n.funnel:
        setup = ('<form method="post" action="/outside/funnel" class="card narrow stack">'
                 '<h2 class="first">Funnel</h2><p>The node is in the tailnet, but not yet on the internet.</p>'
                 '<div class="actions"><button>Turn Funnel on</button></div></form>')
    body = (f'<div class="tablehead"><h1>Files from outside</h1><div class="actions">'
            f'<a class="btn-ghost" href="/admin">Back to admin</a>{switch}</div></div>'
            f'<p>{state} ' + (f'<a class="mono" href="{esc(url)}">{esc(url)}</a>' if url else
                              f'<span class="mono">{esc(config.outside_host())}</span>') + '</p>'
            + setup + '<h2>Signed in from outside</h2>'
            + live(_sessions_table(outside.sessions(), "/outside/end", show_login=True))
            + f'<p class="hint">A computer without Tailscale opens {esc(url or config.outside_host())}, names a '
            'tailnet login and shows a code. Who may: the logins ticked under Admin, and you. The request '
            'turns up for that login alone (Sign-ins, and on every page); once allowed, the browser uses '
            f'Files - nothing else of Hutkeeper - as that login, with its role, until it closes, '
            f'{outside.SESSION_HOURS} h at the latest, or it is ended here or there. Untick a login and its '
            'sessions end. The node runs without root (hutkeeper-funnel.service), the pages in '
            f'a process of their own (hutkeeper-outside.service, port {outside.PORT}). Switch off when '
            'nobody needs it.</p>')
    return page("Files from outside", body, login, here="/admin", banner=False,
                flash=request.query_params.get("msg", ""))


async def _owner_action(request: Request) -> tuple[str | None, object, HTMLResponse | None]:
    login, bad = guard(request)
    if bad:
        return login, None, bad
    if auth.role_of(login) != "owner":
        return login, None, refused("Only the owner lets browsers in from outside.", login)
    return login, await request.form(), None


async def outside_switch(request: Request):
    login, form, bad = await _owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(outside.switch, form.get("on") == "1")
    return back("/outside", msg)


async def outside_connect(request: Request):
    login, form, bad = await _owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(outside.connect, str(form.get("key", "")))
    return back("/outside", msg)


async def outside_funnel(request: Request):
    login, form, bad = await _owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(outside.funnel_on)
    return back("/outside", msg)


async def outside_end(request: Request):
    login, form, bad = await _owner_action(request)
    if bad:
        return bad
    if form.get("all") == "1":
        ok = await run_in_threadpool(outside.end)
    else:
        ok = await run_in_threadpool(outside.end, str(form.get("id", "")))
    return back("/outside", "Signed out." if ok else "No such session.")
