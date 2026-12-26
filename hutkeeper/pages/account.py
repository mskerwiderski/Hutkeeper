"""Account: one's own passkeys, password and signed-in browsers."""

from datetime import datetime, timezone

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .. import auth, passkeys
from .base import PASSKEY_ICON, ago, back, confirm_attr, confirmed, esc, flash_of, page
from .signin import MAY, NEW_PASSWORD, _data, device, refused_passkey


def when(ts: float | None) -> str:
    return ago(datetime.fromtimestamp(ts, timezone.utc) if ts else None)


def _passkeys(request: Request, a: auth.Account) -> str:
    here = passkeys.host_of(request)
    rows = "".join(
        f'<tr><td class="title"><b>{esc(p.name)}</b>'
        + (f'<div class="small muted">only at {esc(p.host)}</div>' if p.host != here else "")
        + f'</td><td class="small muted" data-label="Created">{when(p.created)}</td>'
        f'<td class="small muted" data-label="Last used">{when(p.used)}</td>'
        f'<td class="actions"><form method="post" action="/account/passkey/delete" class="inline" '
        f'{confirm_attr(f"Delete the passkey {p.name}? It no longer signs you in.")}>'
        f'<input type="hidden" name="id" value="{esc(p.id)}"><button class="btn-ghost btn-sm">Delete</button>'
        '</form></td></tr>' for p in auth.passkeys(a.name))
    table = ('<div class="tablewrap"><table class="cards"><thead><tr><th>Passkey</th><th>Created</th>'
             f'<th>Last used</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>' if rows else
             '<div class="empty">No passkey yet - with one you sign in with your face, finger or device code.</div>')
    add = ('<form method="post" action="/account/passkey/new" class="inline"><button>Add a passkey…</button></form>'
           if here else "")
    note = "" if here else '<p class="section-note">Passkeys need HTTPS and a host name; this address has none.</p>'
    return (f'<section class="admin-section"><div class="tablehead"><h2>Passkeys</h2><div class="actions">{add}</div>'
            f'</div>{table}{note}</section>')


def _password(a: auth.Account) -> str:
    off = (f'<form method="post" action="/account/password/off" class="inline" '
           f'{confirm_attr("Switch the password off? Then only your passkeys sign you in.")}>'
           '<button class="btn-ghost">Switch off</button></form>' if a.password and a.passkeys else "")
    text = ("Works beside your passkeys. A new one signs you out in every other browser." if a.password else
            "Off - only your passkeys sign you in.")
    return (f'<form method="post" action="/account/password" class="card narrow stack"><h3 class="first">Password '
            f'<span class="badge {"ok" if a.password else "muted"}">{"on" if a.password else "off"}</span></h3>'
            f'<p class="muted small">{text}</p>'
            f'<input type="hidden" name="username" value="{esc(a.name)}" autocomplete="username">{NEW_PASSWORD}'
            f'<div class="actions"><button>{"Change" if a.password else "Set a"} password</button></div></form>'
            + (f'<div class="actions">{off}</div>' if off else ""))


def _sessions(request: Request, a: auth.Account) -> str:
    mine = request.scope["hutkeeper.session"].id
    ss = auth.sessions(a.name)
    rows = "".join(
        f'<tr><td class="title"><b>{esc(device(s.agent))}</b>'
        + (' <span class="badge ok">this one</span>' if s.id == mine else "")
        + f'<div class="small muted">{esc(s.ip)}</div></td>'
        f'<td class="small muted" data-label="Signed in">{when(s.created)}</td>'
        f'<td class="small muted" data-label="Last used">{when(s.seen)}</td><td class="actions">'
        + ("" if s.id == mine else
           f'<form method="post" action="/account/session/end" class="inline"><input type="hidden" name="id" '
           f'value="{esc(s.id)}"><button class="btn-ghost btn-sm">Sign out</button></form>')
        + '</td></tr>' for s in ss)
    others = ('<form method="post" action="/account/session/end" class="inline"><input type="hidden" name="all" '
              'value="1"><button class="btn-ghost">Sign out all others</button></form>' if len(ss) > 1 else "")
    return (f'<section class="admin-section"><div class="tablehead"><h2>Signed in</h2><div class="actions">{others}'
            '</div></div><div class="tablewrap"><table class="cards"><thead><tr><th>Browser</th><th>Signed in</th>'
            f'<th>Last used</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>'
            f'<p class="section-note">A browser stays signed in for {auth.SESSION_DAYS} days after its last use.</p>'
            '</section>')


def account_page(request: Request) -> HTMLResponse:
    a = auth.account(request.scope["hutkeeper.login"])
    body = (f'<div class="tablehead"><h1>{esc(a.name)}</h1><div class="actions">'
            '<form method="post" action="/signout" class="inline" data-native>'
            f'<button class="btn-ghost">Sign out</button></form></div></div><p>{MAY[a.role]}</p>'
            + _passkeys(request, a) + _sessions(request, a)
            + ('<section class="admin-section"><div class="tablehead"><h2>Files from outside</h2><div class="actions">'
               '<a class="btn-ghost" href="/signins">Let a browser in…</a></div></div><p class="section-note">For a '
               'computer that cannot reach Hutkeeper: it shows a code, you type it here, and it may use the shared files.</p></section>' if a.outside else "")
            + f'<section class="admin-section">{_password(a)}</section>')
    return page("Account", body, a.name, here="/account", flash=flash_of(request))


async def passkey_new(request: Request) -> Response:
    """Asks for a confirmation if need be, then for the passkey's name."""
    bad = await confirmed(request)
    if bad:
        return bad
    label = device(request.headers.get("user-agent", ""))
    return page("Add a passkey", f"""<div class="card narrow signin"><h1>Add a passkey</h1>
<p>Your device or password manager keeps it. For a device that does not share its passkeys, open this page there.</p>
<form method="post" action="/account/passkey/new" class="stack">
<label>Name<input name="label" value="{esc(label)}" maxlength="60" autocomplete="off"></label>
<button type="button" data-passkey="/account/passkey">{PASSKEY_ICON}Create a passkey</button>
<div class="actions"><a class="btn-ghost" href="/account">Cancel</a></div></form></div>""",
                request.scope["hutkeeper.login"], here="/account")


async def passkey_make(request: Request) -> Response:
    session: auth.Session = request.scope["hutkeeper.session"]
    data, purpose = await _data(request), f"add|{session.id}"
    try:
        if request.path_params["step"] == "begin":
            if not session.fresh:
                raise passkeys.Refused("That took too long - go back to Account and start again.")
            return JSONResponse(passkeys.begin_create(request, auth.account(session.account), purpose))
        pid, host, key = passkeys.finish_create(request, data, purpose)
    except passkeys.Refused as e:
        return refused_passkey(e)
    auth.add_passkey(session.account, pid, str(data.get("label") or ""), host, key)
    return JSONResponse({"to": "/account?msg=Passkey+added."})


async def passkey_delete(request: Request) -> Response:
    bad = await confirmed(request)
    if bad:
        return bad
    _, msg = auth.drop_passkey(request.scope["hutkeeper.login"], str((await request.form()).get("id", "")),
                               request.scope["hutkeeper.session"].id)
    return back("/account", msg)


async def password_set(request: Request) -> Response:
    bad = await confirmed(request)
    if bad:
        return bad
    form, session = await request.form(), request.scope["hutkeeper.session"]
    password = str(form.get("password", ""))
    problem = auth.password_problem(password, str(form.get("again", "")))
    if problem:
        return back("/account", f"Not allowed: {problem}")
    await run_in_threadpool(auth.set_password, session.account, password, session.id)
    return back("/account", "Password set - every other browser is signed out.")


async def password_off(request: Request) -> Response:
    bad = await confirmed(request)
    if bad:
        return bad
    return back("/account", auth.drop_password(request.scope["hutkeeper.login"], request.scope["hutkeeper.session"].id)[1])


async def session_end(request: Request) -> Response:
    form, session = await request.form(), request.scope["hutkeeper.session"]
    if form.get("all") == "1":
        auth.end_sessions(session.account, but=session.id)
        return back("/account", "Every other browser is signed out.")
    ok = auth.end_session(str(form.get("id", "")), session.account)
    return back("/account", "Signed out." if ok else "No such session.")
