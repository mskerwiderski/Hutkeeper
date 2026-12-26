"""Getting in: sign in and out, set Hutkeeper up, use a one-time link, confirm it is you."""

import time

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import auth, config, passkeys
from .base import OR, PASSKEY_ICON, client_ip, cookie_name, esc, page, safe_next, session_cookie


def _card(title: str, body: str, status: int = 200) -> HTMLResponse:
    response = page(title, f'<div class="card narrow signin">{body}</div>', status=status)
    response.headers["Cache-Control"] = "no-store"
    return response


def _error(text: str) -> str:
    return f'<p class="error" role="alert">{esc(text)}</p>' if text else ""


def sign_in(request: Request, name: str, response: Response, since: float) -> Response:
    """Starts a session; one this browser had before ends. since: when the
    request came - what signs the account out everywhere meanwhile wins."""
    old, _ = auth.session_of(request.cookies.get(cookie_name(request), ""))
    if old:
        auth.end_session(old.id, old.account)
    token = auth.start_session(name, client_ip(request), request.headers.get("user-agent", ""), since)
    response.headers["Set-Cookie"] = session_cookie(request, token)
    return response


async def _data(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        data = None
    return data if isinstance(data, dict) else {}


def refused_passkey(e: passkeys.Refused) -> JSONResponse:
    return JSONResponse({"error": str(e)}, status_code=400)


# --- sign in, sign out ---------------------------------------------------------------

def _signin_page(request: Request, to: str, name: str = "", error: str = "") -> HTMLResponse:
    ways = []
    if passkeys.host_of(request):
        ways.append(f'<button type="button" data-passkey="/signin/passkey" data-next="{esc(to)}">'
                    f'{PASSKEY_ICON}Sign in with a passkey</button>')
    elif config.url() and not config.url().startswith(f"{request.url.scheme}://{request.headers.get('host', '')}"):
        ways.append(f'<p class="muted small">Passkeys work at <a href="{esc(config.url())}">{esc(config.url())}</a>.</p>')
    ways.append(f"""<form method="post" action="/signin" class="stack" data-native>
<input type="hidden" name="next" value="{esc(to)}">
<label>Name<input name="name" value="{esc(name)}" required autocomplete="username" autocapitalize="off"
 spellcheck="false"></label>
<label>Password<input type="password" name="password" required autocomplete="current-password"></label>
<div class="actions"><button class="btn-ghost">Sign in with password</button></div></form>""")
    return _card("Sign in", f"<h1>{esc(config.name())}</h1>{_error(error)}" + OR.join(ways)
                 + '<p class="hint">No account? An owner of this Hutkeeper creates one and gives you a link.</p>',
                 403 if error else 200)


def signin_page(request: Request) -> Response:
    to = safe_next(request.query_params.get("next", "/"))
    if request.scope["hutkeeper.login"]:
        return RedirectResponse(to, status_code=303)
    if auth.needs_setup():
        return RedirectResponse("/setup", status_code=303)
    return _signin_page(request, to)


async def signin_password(request: Request) -> Response:
    form, since = await request.form(), time.time()
    name, to = str(form.get("name", "")), safe_next(str(form.get("next", "/")))
    ok, msg = await run_in_threadpool(auth.check_password, name, str(form.get("password", "")), client_ip(request))
    if not ok:
        return _signin_page(request, to, name, msg)
    return sign_in(request, name, RedirectResponse(to, status_code=303), since)


async def signin_passkey(request: Request) -> Response:
    data, since = await _data(request), time.time()
    try:
        if request.path_params["step"] == "begin":
            wait = auth.throttle.take({f"passkey|{auth.network(client_ip(request))}": 60})
            if wait:
                raise passkeys.Refused(f"Too many attempts - try again in {wait} minutes.")
            return JSONResponse(passkeys.begin_check(request, "signin"))
        name = passkeys.finish_check(request, data, "signin")
    except passkeys.Refused as e:
        return refused_passkey(e)
    return sign_in(request, name, JSONResponse({"to": safe_next(str(data.get("next") or "/"))}), since)


async def signout(request: Request) -> Response:
    session = request.scope["hutkeeper.session"]
    auth.end_session(session.id, session.account)
    response = RedirectResponse("/signin", status_code=303)
    response.headers["Set-Cookie"] = session_cookie(request, "")
    return response


# --- the first start ------------------------------------------------------------------

def _setup_page(name: str = "", error: str = "") -> HTMLResponse:
    return _card("Set up", f"""<h1>Set up Hutkeeper</h1>{_error(error)}
<p>This Hutkeeper has no owner yet. The terminal of this machine gives you the code:
<span class="mono">hutkeeper setup-code</span></p>
<form method="post" action="/setup" class="stack" data-native>
<label>Setup code<input name="code" required autocomplete="off" autocapitalize="characters" spellcheck="false"
 class="mono" placeholder="XXXX-XXXX-XXXX"></label>
<label>Your name<input name="name" value="{esc(name)}" required autocomplete="username" autocapitalize="off"
 spellcheck="false" placeholder="anna"></label>
<div class="actions"><button>Continue</button></div></form>
<p class="hint">Next you choose how to sign in: a passkey or a password.</p>""", 403 if error else 200)


def setup_page(request: Request) -> Response:
    return _setup_page() if auth.needs_setup() else RedirectResponse("/", status_code=303)


async def setup(request: Request) -> Response:
    form = await request.form()
    name = str(form.get("name", ""))
    bad, token = auth.set_up(str(form.get("code", "")), name, client_ip(request))
    return _setup_page(name, bad) if bad else RedirectResponse(f"/welcome/{token}", status_code=303)


# --- a one-time link: a new account, or somebody who gets access again -------------------

MAY = {"owner": "You are an <b>owner</b>: you may do everything, also decide who else gets in.",
       "operate": "You may <b>operate</b> Hutkeeper: everything except Admin. Through Claude that is as much as a "
                  "shell on this machine.",
       "view": "You may <b>view</b>: look at projects, plugins and shared files, change nothing."}


def _gone() -> HTMLResponse:
    return _card("Link ended", '<h1>This link has ended</h1><p>A link works once and for '
                 f'{auth.LINK_HOURS} hours. An owner of this Hutkeeper can give you a new one.</p>'
                 '<p><a class="btn-ghost" href="/signin">Sign in</a></p>', 410)


def _welcome(request: Request, a: auth.Account, token: str, error: str = "") -> HTMLResponse:
    ways = []
    if passkeys.host_of(request):
        ways.append(f"""<form class="stack" method="post" action="/welcome/{esc(token)}" data-native>
<label>Name of the passkey<input name="label" value="{esc(device(request.headers.get("user-agent", "")))}"
 maxlength="60" autocomplete="off"></label>
<button type="button" data-passkey="/welcome/{esc(token)}/passkey">{PASSKEY_ICON}Create a passkey</button>
<p class="muted small">Recommended: you then sign in with your face, finger or device code.</p></form>""")
    ways.append(f"""<form method="post" action="/welcome/{esc(token)}" class="stack" data-native>
<input type="hidden" name="username" value="{esc(a.name)}" autocomplete="username">
{NEW_PASSWORD}<div class="actions"><button class="btn-ghost">Set a password</button></div></form>""")
    return _card("Welcome", f'<h1>Welcome, {esc(a.name)}</h1>{_error(error)}<p>{MAY[a.role]}</p>'
                 '<p>Choose how you sign in; you can add the other later.</p>' + OR.join(ways),
                 403 if error else 200)


NEW_PASSWORD = (f'<label>New password (at least {auth.MIN_PASSWORD} characters)<input type="password" name="password" '
                f'required minlength="{auth.MIN_PASSWORD}" autocomplete="new-password"></label>'
                '<label>Once more<input type="password" name="again" required autocomplete="new-password"></label>')


def welcome_page(request: Request) -> Response:
    a = auth.link_account(request.path_params["token"])
    return _welcome(request, a, request.path_params["token"]) if a else _gone()


async def welcome_password(request: Request) -> Response:
    token = request.path_params["token"]
    a, form = auth.link_account(token), await request.form()
    if a is None:
        return _gone()
    password = str(form.get("password", ""))
    bad = auth.password_problem(password, str(form.get("again", "")))
    if bad:
        return _welcome(request, a, token, bad)
    since = time.time()
    name = await run_in_threadpool(auth.join_with_password, token, password)
    return sign_in(request, name, RedirectResponse("/", status_code=303), since) if name else _gone()


async def welcome_passkey(request: Request) -> Response:
    token, data, since = request.path_params["token"], await _data(request), time.time()
    a = auth.link_account(token)
    try:
        if a is None:
            raise passkeys.Refused("This link has ended.")
        purpose = f"link|{token}"
        if request.path_params["step"] == "begin":
            return JSONResponse(passkeys.begin_create(request, a, purpose))
        pid, host, key = passkeys.finish_create(request, data, purpose)
        name = auth.join_with_passkey(token, pid, str(data.get("label") or ""), host, key)
        if name is None:
            raise passkeys.Refused("This link has ended.")
    except passkeys.Refused as e:
        return refused_passkey(e)
    return sign_in(request, name, JSONResponse({"to": "/"}), since)


# --- confirm it is you (pages/base.confirmed asks) -----------------------------------------

async def confirm_passkey(request: Request) -> Response:
    """Confirms the session; the page then sends its form again."""
    session: auth.Session = request.scope["hutkeeper.session"]
    data, purpose = await _data(request), f"confirm|{session.id}"
    try:
        if request.path_params["step"] == "begin":
            return JSONResponse(passkeys.begin_check(request, purpose, session.account))
        passkeys.finish_check(request, data, purpose, session.account)
    except passkeys.Refused as e:
        return refused_passkey(e)
    auth.confirm_session(session)
    return JSONResponse({"to": None})


def device(agent: str) -> str:
    """A browser in words: 'Safari on iPhone'."""
    on = next((name for sign, name in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"),
                                       ("Macintosh", "Mac"), ("Windows", "Windows"), ("CrOS", "ChromeOS"),
                                       ("Linux", "Linux")) if sign in agent), "")
    browser = next((name for sign, name in (("Edg", "Edge"), ("Firefox", "Firefox"), ("FxiOS", "Firefox"),
                                            ("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari"),
                                            ("AppleWebKit", "Web app")) if sign in agent), "")
    return " on ".join(x for x in (browser, on) if x) or "Unknown browser"
