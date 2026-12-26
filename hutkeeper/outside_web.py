"""The outside process: Hutkeeper's Files on the internet, through Funnel
(outside.py). It has the sign-in and the Files pages (pages/files.py) - no projects,
no Remote Control, no trust terminal, no plugins, no admin: what is not
routed here cannot be reached from out there, whatever a request says.

OutsideGate stands in front of all of it: as in gate.py, but with the sessions
from outside. A session of Hutkeeper itself counts for nothing here, nor the
other way round, and a session counts only while its account may still sign in
from outside.

Listens on 127.0.0.1 only (hutkeeper-outside.service); the node
(config.outside_host) funnels to it.
"""

from urllib.parse import quote

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import outside
from .gate import Gate
from .pages import base, files
from .pages.base import esc

COOKIE, ASKED = "__Host-hutkeeper-files", "__Host-hutkeeper-asked"


class OutsideGate(Gate):
    def is_open(self, path: str) -> bool:
        return path == "/-/signin" or path.startswith(("/-/signin/", "/static/"))

    def door(self) -> str:
        return "/-/signin"

    def identify(self, request: Request) -> None:
        request.scope["hutkeeper.login"] = outside.login_of(request.cookies.get(COOKIE, ""))

    async def __call__(self, scope, receive, send) -> None:
        mark = base.OUTSIDE.set(True)
        try:
            await super().__call__(scope, receive, send)
        finally:
            base.OUTSIDE.reset(mark)


def _cookie(response, name: str, value: str, max_age: int | None = None) -> None:
    """Lax, as in base.session_cookie: a link to a file finds you signed in."""
    response.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax")


def _forget(response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=True, samesite="lax")


# Asks every 2 s what became of the request; once allowed the answer brings
# the session cookie, and Files opens.
WAIT_JS = """<script>
(() => {
  async function poll() {
    try {
      const r = await fetch('/-/signin/wait', {credentials: 'same-origin', cache: 'no-store'});
      const d = await r.json();
      if (d.state !== 'waiting') return location.replace(d.to);
    } catch (e) { /* the network blinked: ask again */ }
    setTimeout(poll, 2000);
  }
  setTimeout(poll, 2000);
})();
</script>"""


def _signin_page(body: str, status: int = 200) -> HTMLResponse:
    return base.page("Sign in", f'<div class="card narrow signin">{body}</div>', status=status)


def signin_page(request: Request):
    if request.scope.get("hutkeeper.login"):
        return RedirectResponse("/files", status_code=303)
    code, login = outside.request_of(request.cookies.get(ASKED, ""))
    to = base.safe_next(request.query_params.get("next", ""))
    if code:
        return _signin_page(f"""<h1>Allow this browser</h1>
<p>Open Hutkeeper as <b>{esc(login)}</b> - on your phone, say - and allow the
sign-in with this code:</p>
<p class="signin-code mono">{esc(code)}</p>
<p class="muted small">Hutkeeper shows it to {esc(login)} alone, on every page while it waits and under
Sign-ins. Allow it only if the code there is the one here. This page goes on by itself; the request ends
after {outside.REQUEST_MINUTES} minutes. Nothing shows up there? Then there is no such account, or an owner has
not allowed it to sign in from outside (Admin).</p>
<noscript><p><a class="btn" href="/-/signin/wait?go=1">Continue</a></p></noscript>
<form method="post" action="/-/signin/cancel"><button class="btn-ghost">Cancel</button></form>{WAIT_JS}""")
    note = request.query_params.get("msg", "")
    return _signin_page(f"""<h1>Hutkeeper Files</h1>
{f'<p class="error">{esc(note)}</p>' if note else ''}
<p>Name your Hutkeeper account; you then allow this browser on a device where you are signed in
to Hutkeeper. You stay signed in until the browser closes, {outside.SESSION_HOURS} hours at the
latest.</p>
<form method="post" action="/-/signin" class="stack"><input type="hidden" name="next" value="{esc(to)}">
<label>Account<input name="login" required autocomplete="username" autocapitalize="off"
 spellcheck="false"></label>
<div class="actions"><button>Ask to sign in</button></div></form>""")


async def signin_ask(request: Request):
    form = await request.form()
    name, to = str(form.get("login", "")), base.safe_next(str(form.get("next", "")))
    asked = await run_in_threadpool(outside.ask, name, base.client_ip(request), request.headers.get("user-agent", ""),
                                    to if to.startswith("/files") else "/files")
    if asked is None:
        return RedirectResponse("/-/signin?msg=" + quote("Too many sign-ins wait already - try again in a "
                                                         "few minutes."), status_code=303)
    response = RedirectResponse("/-/signin", status_code=303)
    _cookie(response, ASKED, asked[0], max_age=outside.REQUEST_MINUTES * 60)
    return response


async def signin_cancel(request: Request):
    """Back to naming an account; the request is gone everywhere."""
    await run_in_threadpool(outside.withdraw, request.cookies.get(ASKED, ""))
    response = RedirectResponse("/-/signin", status_code=303)
    _forget(response, ASKED)
    return response


ENDED = {"denied": "That sign-in was denied.", "gone": "That sign-in has ended - ask again."}


async def signin_wait(request: Request):
    """What became of the request - for WAIT_JS, or with ?go as a link without it."""
    state, session, to = await run_in_threadpool(outside.poll, request.cookies.get(ASKED, ""))
    if state in ENDED:
        to = "/-/signin?msg=" + quote(ENDED[state])
    response = (RedirectResponse(to or "/-/signin", status_code=303) if "go" in request.query_params else
                JSONResponse({"state": state, "to": to}))
    response.headers["Cache-Control"] = "no-store"
    if session:
        _cookie(response, COOKIE, session)  # no max-age: it ends with the browser
    if state != "waiting":
        _forget(response, ASKED)
    return response


def signout_page(request: Request):
    login = request.scope.get("hutkeeper.login")
    return base.page("Sign out", '<div class="card narrow"><h1>Sign out</h1><p>This browser leaves '
                    'Hutkeeper Files; to come back it has to ask again.</p>'
                    '<form method="post" action="/-/signout"><button>Sign out</button></form></div>',
                    login, here="/-/signout")


async def signout(request: Request):
    await run_in_threadpool(outside.end, "", request.cookies.get(COOKIE, ""))
    response = RedirectResponse("/-/signin?msg=" + quote("Signed out."), status_code=303)
    _forget(response, COOKIE)
    return response


def home(request: Request):
    return RedirectResponse("/files", status_code=303)


pages = Starlette(routes=[
    Route("/", home),
    Route("/-/signin", signin_page),
    Route("/-/signin", signin_ask, methods=["POST"]),
    Route("/-/signin/wait", signin_wait),
    Route("/-/signin/cancel", signin_cancel, methods=["POST"]),
    Route("/-/signout", signout_page),
    Route("/-/signout", signout, methods=["POST"]),
    Route("/files", files.files_page),
    Route("/files/-/upload", files.files_upload, methods=["POST"]),
    Route("/files/-/zip", files.files_zip, methods=["POST"]),
    Route("/files/-/delete", files.files_delete, methods=["POST"]),
    Route("/files/-/rename", files.files_rename, methods=["POST"]),
    Route("/files/-/mkdir", files.files_mkdir, methods=["POST"]),
    Route("/files/-/trash", files.files_trash_page),
    Route("/files/-/trash/{project}/{stamp}", files.files_trashed),
    Route("/files/-/restore", files.files_restore, methods=["POST"]),
    Route("/files/-/empty", files.files_empty, methods=["POST"]),
    Route("/files/{path:path}", files.file_or_folder),
    Mount("/static", StaticFiles(directory=base.STATIC_DIR), name="static"),
], exception_handlers={HTTPException: base.http_error, Exception: base.server_error})

app = OutsideGate(pages)
