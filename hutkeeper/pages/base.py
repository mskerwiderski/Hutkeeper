"""The frame every page shares: head, navigation, formatting, who asks and what is refused."""

import contextvars
import hashlib
import html as html_lib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse

from .. import __version__, auth, config, passkeys, projects

APP_NAME = "Hutkeeper"

STATIC_DIR = Path(__file__).parent.parent / "static"

_asset_cache: dict[str, str] = {}

# a hut: its roof is a prompt, its door the cursor (static/favicon.svg)
LOGO = """<svg class="brand-logo" viewBox="0 0 64 64" aria-hidden="true">
<defs><linearGradient id="hdrGrad" gradientUnits="userSpaceOnUse" x1="8" y1="8" x2="56" y2="56">
<stop offset="0" stop-color="#4f8cff"/><stop offset="1" stop-color="#7b6cff"/></linearGradient></defs>
<rect width="64" height="64" rx="15" fill="url(#hdrGrad)"/>
<path d="M12 36L32 15l20 21" fill="none" stroke="#fff" stroke-width="7" stroke-linecap="round" stroke-linejoin="round"/>
<rect x="26.5" y="35" width="11" height="16" rx="2" fill="#ffd166"/></svg>"""

_ICON_LIST = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
              ' stroke-width="1.8" stroke-linecap="round"><path d="M8 6h12M8 12h12M8 18h12"/>'
              '<circle cx="4" cy="6" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="18" r="1"/>'
              '</g></svg>')

_ICON_PLUG = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
              ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
              '<path d="M9 3v5M15 3v5M6.5 8h11v3a5.5 5.5 0 0 1-11 0z"/><path d="M12 16.5V21"/>'
              '</g></svg>')

_ICON_KEY = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
             ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
             '<circle cx="8" cy="14" r="4"/><path d="M11 11l8-8M16 6l2 2M14 8l2 2"/></g></svg>')

_ICON_FOLDER = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
                ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                '<path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4.2l2 2h8.8A1.5 1.5 0 0 1 21 9.5v8a1.5 1.5 0 0 1-1.5 1.5h-15'
                'A1.5 1.5 0 0 1 3 17.5z"/></g></svg>')

_ICON_OUT = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
             ' stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
             '<path d="M14 4h4a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-4M10 16l-4-4 4-4M6 12h10"/></g></svg>')

_ICON_USER = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor"'
              ' stroke-width="1.8" stroke-linecap="round"><circle cx="12" cy="8" r="3.6"/>'
              '<path d="M5 20c.6-3.8 3.4-6 7-6s6.4 2.2 7 6"/></g></svg>')

NAV = (("/", "Projects", _ICON_LIST), ("/plugins", "Plugins", _ICON_PLUG), ("/files", "Files", _ICON_FOLDER))

# Files from outside (outside_web.py): Files and signing out, nothing else
NAV_OUTSIDE = (("/files", "Files", _ICON_FOLDER), ("/-/signout", "Sign out", _ICON_OUT))

NAV_OWNER = NAV + (("/admin", "Admin", _ICON_KEY),)

# in the tab bar only: in the header the name leads there
TAB_ACCOUNT = (("/account", "Account", _ICON_USER),)

# True while a request of the outside process (outside_web.py) is answered:
# the pages then link only to what that process has.
OUTSIDE: contextvars.ContextVar[bool] = contextvars.ContextVar("outside", default=False)


def esc(s: object) -> str:
    return html_lib.escape(str(s), quote=True)


def asset(rel: str) -> str:
    """Static path with a content hash as ?v= (cache busting)."""
    if rel not in _asset_cache:
        try:
            v = hashlib.md5((STATIC_DIR / rel).read_bytes()).hexdigest()[:8]
        except OSError:
            v = "0"
        _asset_cache[rel] = f"/static/{rel}?v={v}"
    return _asset_cache[rel]


# html.standalone in the iPhone web app (home screen): no Back, files open on
# their own there - see _viewer
STANDALONE_JS = ("<script>if (navigator.standalone || matchMedia('(display-mode: standalone)').matches)"
                 " document.documentElement.classList.add('standalone');"
                 " document.documentElement.classList.add('js');</script>")


def jump_list(items: tuple, role: str | None) -> str:
    """What ⌘K jumps to (static/app.js): the pages, each project and its files."""
    out = [{"kind": "Page", "label": label, "url": url} for url, label, _ in items]
    for n in projects.project_names():
        out.append({"kind": "Project", "label": n, "hint": "sessions" if auth.can_operate(role) else "",
                    "url": f"/project/{quote(n)}/sessions" if auth.can_operate(role) else "/"})
        out.append({"kind": "Files", "label": n, "url": file_url(n)})
    return ('<script type="application/json" id="rc-jump">'
            + json.dumps(out).replace("<", "\\u003c") + "</script>")

SEARCH_ICON = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor" '
               'stroke-width="2" stroke-linecap="round"><circle cx="11" cy="11" r="6.5"/>'
               '<path d="M16 16l4.5 4.5"/></g></svg>')


def page(title: str, body: str, login: str | None = None, status: int = 200,
         here: str = "/", flash: str = "", full: bool = False) -> HTMLResponse:
    """full: as wide as the design goes."""
    nav = tabbar = jump = ""
    if login:
        role = auth.role_of(login)
        me = esc(login) if OUTSIDE.get() else f'<a href="/account" title="Your account">{esc(login)}</a>'
        items = NAV_OUTSIDE if OUTSIDE.get() else NAV_OWNER if role == "owner" else NAV
        nav = "".join(f'<a class="nav-link{" active" if url == here else ""}" href="{url}">{label}</a>'
                      for url, label, _ in items) + f'<span class="nav-user">{me}</span>'
        tabbar = ('<nav class="tabbar-bottom" aria-label="Main navigation">' + "".join(
            f'<a class="tab{" active" if url == here else ""}" href="{url}">{icon}<span>{label}</span></a>'
            for url, label, icon in items + (() if OUTSIDE.get() else TAB_ACCOUNT)) + '</nav>')
        if role and not OUTSIDE.get():
            jump = jump_list(items, role)
            nav = (f'<button type="button" class="jumpbtn" data-palette aria-label="Jump to (⌘K)">'
                   f'{SEARCH_ICON}<span>Jump to</span><kbd>⌘K</kbd></button>' + nav)
    if flash:
        lines = "<br>".join(esc(x) for x in flash.split("\n"))
        body = f'<div class="flash" data-msg>{lines}</div>' + body
    return HTMLResponse(f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="#0a0e13" media="(prefers-color-scheme: dark)">
<meta name="theme-color" content="#f3f5f9" media="(prefers-color-scheme: light)">
<title>{APP_NAME} · {esc(title)}</title>
<link rel="icon" type="image/svg+xml" href="{asset('favicon.svg')}">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="{APP_NAME}">
<link rel="apple-touch-icon" href="{asset('apple-touch-icon.png')}">
<link rel="manifest" href="{asset('site.webmanifest')}">
{STANDALONE_JS}
<link rel="stylesheet" href="{asset('ui/tokens.css')}">
<link rel="stylesheet" href="{asset('ui/components.css')}">
<link rel="stylesheet" href="{asset('app.css')}">
<script src="{asset('app.js')}"></script>
</head>
<body class="{"full" if full else "wide"}">
<header><a href="/" class="brand">{LOGO}{APP_NAME}</a><nav>{nav}</nav></header>
<main>{body}</main>
{tabbar}{jump}
<footer>{APP_NAME}{f" v{__version__} · {esc(config.name())}" if login else ""}</footer>
</body>
</html>""", status_code=status)


# --- formatting ---------------------------------------------------------------

def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def ago(when: datetime | None, now: datetime | None = None) -> str:
    """Relative time - no time zone needed (the machine runs in its own zone)."""
    if when is None:
        return "–"
    now = now or datetime.now(timezone.utc)
    s = (now - when).total_seconds()
    if s < 90:
        return "just now"
    for div, unit in ((86400 * 30, "mo"), (86400, "d"), (3600, "h"), (60, "min")):
        if s >= div:
            return f"{int(s // div)} {unit} ago"
    return "just now"


def mode_options(current: str) -> str:
    opts = {**projects.MODES, **({} if current in projects.MODES else {current: current})}
    return "".join(f'<option value="{esc(k)}"{" selected" if k == current else ""}'
                   f'{"" if k in projects.MODES else " disabled"}>{esc(v)}</option>'
                   for k, v in opts.items())


def machine_mode_text() -> str:
    m = projects.machine_mode()
    return (f"This machine's default, for every project without a mode of its own: "
            f"{esc(projects.MODES.get(m, m))} (~/.claude/settings.json).")

LIVE_EVERY = 15  # seconds; a page takes about 1 s on this machine

LIVE_SCRIPT = f"<script>RC.live({LIVE_EVERY}000)</script>"


def live_box(body: str, box: str = "live") -> str:
    """Status that refreshes itself (RC.live in static/app.js): while the tab is visible
    the page fetches itself again and morphs every such box to match, then fires
    `live-swap` on document. LIVE_SCRIPT starts it, once per page."""
    return f'<div id="{box}" data-live>{body}</div>'


def fold_button(name: str) -> str:
    """Folds one [data-name] in a [data-fold] list (RC.fold); hidden without JavaScript."""
    return (f'<button type="button" class="icon fold" aria-expanded="true" aria-label="Details of {esc(name)}" hidden>'
            '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 9 6 6 6-6" fill="none" stroke="currentColor" '
            'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></button>')


FOLD_ALL = ('<label class="foldall" hidden><input type="checkbox" role="switch" data-fold-all>'
            '<span>Expand all</span></label>')
FOLD_SCRIPT = "<script>RC.fold()</script>"


def live(body: str) -> str:
    """One live box and its script. The flash message stays outside."""
    return live_box(body) + LIVE_SCRIPT


# --- who, and from where ------------------------------------------------------

def who(request: Request) -> tuple[str | None, str | None]:
    """The account this request is signed in as, and its role. Set by the gate
    in front (gate.py; outside_web.Gate), never read from a header."""
    login = request.scope.get("hutkeeper.login")
    return login, auth.role_of(login)


LOCAL = ("localhost", "127.0.0.1")


def client_ip(request: Request) -> str:
    """Behind a proxy on this machine uvicorn puts the browser's address here."""
    return request.client.host if request.client else ""


def same_origin(request: Request) -> bool:
    """The browser sends the session cookie also with a request another web
    page makes it send. So actions only come from our own pages - and not from
    http://, where anybody on the way could have written the page."""
    origin = request.headers.get("origin")
    if origin:
        o = urlparse(origin)
        return o.netloc == request.headers.get("host", "") and (o.scheme == "https" or o.hostname in LOCAL)
    return request.headers.get("sec-fetch-site") == "same-origin"


def _plain(request: Request) -> bool:
    """http://localhost, through an SSH tunnel: the one address without HTTPS."""
    return request.url.scheme == "http" and request.url.hostname in LOCAL


def cookie_name(request: Request) -> str:
    """__Host-: browsers take it only over HTTPS and from this very host."""
    return "hutkeeper" if _plain(request) else "__Host-hutkeeper"


def session_cookie(request: Request, token: str) -> str:
    """The Set-Cookie value; an empty token takes the cookie away. Lax, not
    Strict: a link to a file, opened from the Claude app, finds you signed in."""
    age = auth.SESSION_DAYS * 86400 if token else 0
    return (f"{cookie_name(request)}={token}; Max-Age={age}; Path=/; HttpOnly; SameSite=Lax"
            + ("" if _plain(request) else "; Secure"))


def safe_next(url: str) -> str:
    """Where to after signing in: a path of our own, else the start."""
    return url if re.fullmatch(r"/(?![/\\])[^\\\s\x00-\x1f]*", url) else "/"


def back(url: str, msg: str) -> RedirectResponse:
    return RedirectResponse(f"{url}?msg={quote(msg)}", status_code=303)


def flash_of(request: Request) -> str:
    """What `back` said - but not what a link from elsewhere puts into our mouth."""
    ours = request.headers.get("sec-fetch-site", "same-origin") == "same-origin"
    return request.query_params.get("msg", "") if ours else ""


def denied(login: str | None) -> HTMLResponse:
    return page("No access", '<div class="card narrow"><h1>No access</h1><p>You are not signed in, or your '
                'account may no longer use Hutkeeper.</p><p><a class="btn" href="/signin">Sign in</a></p></div>',
                status=403)


def refused(text: str, login: str | None = None) -> HTMLResponse:
    return error_page(login, 403, "Refused", text)


def error_page(login: str | None, status: int, title: str, text: str) -> HTMLResponse:
    """With header and tab bar for a login with access: the iPhone web app has
    no Back, a page without them is a dead end."""
    home = '<a class="btn-ghost" href="/files">Back to files</a>' if OUTSIDE.get() else (
        '<a class="btn-ghost" href="/">Back to projects</a>')
    return page(title, f'<div class="card narrow"><h1>{esc(title)}</h1><p>{esc(text)}</p>'
                f'<p>{home}</p></div>', login if auth.role_of(login) else None, status)


async def http_error(request: Request, exc: HTTPException) -> HTMLResponse:
    """Starlette's own 404 and 405 - otherwise a bare line of text."""
    text = "There is no such page." if exc.status_code == 404 else str(exc.detail)
    return error_page(who(request)[0], exc.status_code, str(exc.detail), text)


async def server_error(request: Request, exc: Exception) -> HTMLResponse:
    """A crash (uvicorn still logs it): a page, not a bare line of text."""
    return error_page(who(request)[0], 500, "Something went wrong",
                      "Hutkeeper ran into an error; its log: journalctl --user -u hutkeeper")


def guard(request: Request) -> tuple[str | None, HTMLResponse | None]:
    """For POST actions: an operator, from our own page."""
    login, role = who(request)
    if role is None:
        return login, denied(login)
    if not auth.can_operate(role):
        return login, refused("Your login may only look, not change anything.", login)
    if not same_origin(request):
        return login, refused("This action did not come from a Hutkeeper page.", login)
    return login, None


def operator_page(request: Request) -> tuple[str | None, HTMLResponse | None]:
    login, role = who(request)
    if role is None:
        return login, denied(login)
    if not auth.can_operate(role):
        return login, refused("Your login may only look, not change anything.", login)
    return login, None


# --- files: what you and Claude share ------------------------------------------

def file_url(rel: str) -> str:
    return "/files/" + quote(rel)


def confirm_attr(text: str) -> str:
    """Asked in a dialog before the form goes (static/app.js)."""
    return f'data-confirm="{esc(text)}"'


def owner_page(request: Request) -> tuple[str | None, HTMLResponse | None]:
    login, role = who(request)
    if role is None:
        return login, denied(login)
    if role != "owner":
        return login, refused(OWNER_ONLY, login)
    return login, None


OWNER_ONLY = "Only an owner may do that."


async def owner_action(request: Request, fresh: bool = False) -> tuple[str | None, FormData, HTMLResponse | None]:
    """For POST actions of an owner: (login, form, what to answer instead).
    fresh: asks for a confirmation when the last one is too long ago."""
    login, bad = guard(request)
    if not bad and auth.role_of(login) != "owner":
        bad = refused(OWNER_ONLY, login)
    if not bad and fresh:
        bad = await confirmed(request)
    return login, FormData() if bad else await request.form(), bad


# --- "Confirm it is you" ------------------------------------------------------------

async def confirmed(request: Request) -> HTMLResponse | None:
    """None if this session signed in or confirmed within auth.FRESH_MINUTES.
    Else the page that asks: it holds what the form sent and sends it here
    again, together with the password - or after a passkey, which confirms the
    session by itself (signin.confirm_passkey)."""
    session: auth.Session = request.scope["hutkeeper.session"]
    if session.fresh:
        return None
    form, error = await request.form(), ""
    if form.get("confirm_password"):
        ok, error = await run_in_threadpool(auth.check_password, session.account,
                                            str(form["confirm_password"]), client_ip(request), session.id)
        if ok:
            auth.confirm_session(session)
            return None
    a = auth.account(session.account)
    here = any(p.host == passkeys.host_of(request) for p in auth.passkeys(a.name))
    sent = "".join(f'<input type="hidden" name="{esc(k)}" value="{esc(v)}">'
                   for k, v in form.multi_items() if k not in ("confirm_password", "username"))
    ways = [f'<button type="button" data-passkey="/confirm/passkey">{PASSKEY_ICON}Confirm with a passkey</button>'
            ] if here else []
    if a.password:
        ways.append(f'<input type="hidden" name="username" value="{esc(a.name)}" autocomplete="username">'
                    '<label>Password<input type="password" name="confirm_password" required '
                    'autocomplete="current-password"></label>'
                    f'<div class="actions"><button{" class=btn-ghost" if here else ""}>Confirm</button></div>')
    if not ways:
        ways = ['<p class="error">Your passkeys belong to another address. In the terminal of this machine: '
                f'<span class="mono">hutkeeper reset-access {esc(a.name)}</span></p>']
    response = page("Confirm it is you", '<div class="card narrow signin"><h1>Confirm it is you</h1>'
                    + (f'<p class="error">{esc(error)}</p>' if error else "")
                    + '<p>This changes who gets in. Hutkeeper asks again when you last confirmed more than '
                    f'{auth.FRESH_MINUTES} minutes ago.</p>'
                    f'<form method="post" action="{esc(quote(request.url.path))}" class="stack">{sent}'
                    + OR.join(ways) + '</form></div>', a.name, 403,
                    here=next((h for p, h in (("/account", "/account"), ("/signins", "/files"))
                               if request.url.path.startswith(p)), "/admin"))
    response.headers["Cache-Control"] = "no-store"
    return response


OR = '<div class="or">or</div>'
PASSKEY_ICON = ('<svg class="pk" viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor" '
                'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="7.5" r="3.5"/>'
                '<path d="M3 20c.4-3.8 2.8-6 6-6 1.1 0 2.1.3 3 .7"/><circle cx="17" cy="13" r="2.6"/>'
                '<path d="M17 15.6V21l1.8-1.5"/></g></svg>')
