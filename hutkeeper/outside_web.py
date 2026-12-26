"""The outside process: Hutkeeper's Files on the internet, through Funnel
(outside.py). It has the sign-in and the Files pages (pages/files.py) - no projects,
no Remote Control, no trust terminal, no plugins, no admin: what is not
routed here cannot be reached from out there, whatever a request says.

Gate stands in front of all of it. Who a request is comes from the session
cookie only: every Tailscale-* header is dropped first, and without a
session nothing answers but the sign-in and the styles. A session counts only
while its login may still sign in from outside (Admin); else it ends there.
Every answer forbids being framed by another page.

Listens on 127.0.0.1:8791 only (hutkeeper-outside.service); the node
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

from . import auth, outside
from .pages import base, files
from .pages.base import esc

COOKIE, ASKED = "rcf_session", "rcf_signin"
OPEN = ("/-/signin", "/static/")     # what a browser that is not signed in may reach
HEADERS = [(b"x-frame-options", b"DENY"), (b"referrer-policy", b"same-origin"),
           (b"content-security-policy", b"frame-ancestors 'none'")]


class Gate:
    """Pure ASGI, around the whole app."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        scope["headers"] = [(k, v) for k, v in scope["headers"] if not k.lower().startswith(b"tailscale-")]
        token = Request(scope).cookies.get(COOKIE, "")
        login = await run_in_threadpool(outside.login_of, token) if token else None
        if login and not auth.may_outside(login):  # the right was taken away meanwhile
            await run_in_threadpool(outside.end, "", token)
            login = None
        scope["hutkeeper.outside"] = True
        scope["hutkeeper.login"] = login

        async def guarded(message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = list(message.get("headers", [])) + HEADERS
            await send(message)

        mark = base.OUTSIDE.set(True)
        try:
            if login is None and not scope["path"].startswith(OPEN):
                if scope["method"] in ("GET", "HEAD"):
                    response = RedirectResponse("/-/signin", status_code=303)
                else:
                    response = JSONResponse({"ok": False, "msg": "Signed out - sign in again."}, status_code=401)
                return await response(scope, receive, guarded)
            await self.app(scope, receive, guarded)
        finally:
            base.OUTSIDE.reset(mark)


def _cookie(response, name: str, value: str, path: str = "/", max_age: int | None = None) -> None:
    response.set_cookie(name, value, max_age=max_age, path=path, secure=True, httponly=True, samesite="strict")


def _client(request: Request) -> str:
    """The address Tailscale names for the browser, else the connection's."""
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return forwarded or (request.client.host if request.client else "")


# Asks every 2 s what became of the request; once allowed the answer brings
# the session cookie, and Files opens.
WAIT_JS = """<script>
(() => {
  async function poll() {
    try {
      const r = await fetch('/-/signin/wait', {credentials: 'same-origin', cache: 'no-store'});
      const d = await r.json();
      if (d.state === 'allowed') return location.replace('/files');
      if (d.state !== 'waiting') return location.reload();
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
    if code:
        return _signin_page(f"""<h1>Allow this browser</h1>
<p>Open Hutkeeper in the tailnet as <b>{esc(login)}</b> - on your iPhone, say - and allow the
sign-in with this code:</p>
<p class="signin-code mono">{esc(code)}</p>
<p class="muted small">Hutkeeper shows it to {esc(login)} alone, on every page while it waits and under
Sign-ins. Allow it only if the code there is the one here. This page goes on by itself; the request ends
after {outside.REQUEST_MINUTES} minutes.</p>
<form method="post" action="/-/signin/cancel"><button class="btn-ghost">Cancel</button></form>{WAIT_JS}""")
    note = request.query_params.get("msg", "")
    return _signin_page(f"""<h1>Hutkeeper Files</h1>
{f'<p class="error">{esc(note)}</p>' if note else ''}
<p>Files from outside the tailnet. Name your tailnet login; you then allow this browser in Hutkeeper
in the tailnet. You stay signed in until the browser closes, {outside.SESSION_HOURS} hours at the
latest.</p>
<form method="post" action="/-/signin" class="stack">
<label>Tailnet login<input type="email" name="login" required autocomplete="username" autocapitalize="off"
 spellcheck="false" placeholder="name@example.com"></label>
<div class="actions"><button>Ask to sign in</button></div></form>""")


async def signin_ask(request: Request):
    if not base.same_origin(request):
        return _signin_page("<h1>Refused</h1><p>That did not come from this page.</p>", 403)
    login = str((await request.form()).get("login", "")).strip().lower()
    if not auth.may_outside(login):  # no such login, or not from outside: the same answer
        return RedirectResponse("/-/signin?msg=" + quote(f"{login or 'That login'} may not sign in from "
                                                         "outside - the owner allows it under Admin."), 303)
    asked = await run_in_threadpool(outside.ask, login, _client(request), request.headers.get("user-agent", ""))
    if asked is None:
        return RedirectResponse("/-/signin?msg=" + quote("Too many sign-ins wait already - try again in a "
                                                             "few minutes."), status_code=303)
    response = RedirectResponse("/-/signin", status_code=303)
    _cookie(response, ASKED, asked[0], path="/-/signin", max_age=outside.REQUEST_MINUTES * 60)
    return response


async def signin_cancel(request: Request):
    """Back to naming a login; the request is gone everywhere."""
    if not base.same_origin(request):
        return _signin_page("<h1>Refused</h1><p>That did not come from this page.</p>", 403)
    await run_in_threadpool(outside.withdraw, request.cookies.get(ASKED, ""))
    response = RedirectResponse("/-/signin", status_code=303)
    response.delete_cookie(ASKED, path="/-/signin")
    return response


async def signin_wait(request: Request):
    state, session = await run_in_threadpool(outside.poll, request.cookies.get(ASKED, ""))
    response = JSONResponse({"state": state}, headers={"Cache-Control": "no-store"})
    if session:
        _cookie(response, COOKIE, session)  # no max-age: it ends with the browser
    if state != "waiting":
        response.delete_cookie(ASKED, path="/-/signin")
    return response


def signout_page(request: Request):
    login = request.scope.get("hutkeeper.login")
    return base.page("Sign out", '<div class="card narrow"><h1>Sign out</h1><p>This browser leaves '
                    'Hutkeeper Files; to come back it has to ask again.</p>'
                    '<form method="post" action="/-/signout"><button>Sign out</button></form></div>',
                    login, here="/-/signout")


async def signout(request: Request):
    if not base.same_origin(request):
        return base.refused("This action did not come from a Hutkeeper page.", request.scope.get("hutkeeper.login"))
    await run_in_threadpool(outside.end, "", request.cookies.get(COOKIE, ""))
    response = RedirectResponse("/-/signin?msg=" + quote("Signed out."), status_code=303)
    response.delete_cookie(COOKIE, path="/")
    return response


def home(request: Request):
    return RedirectResponse("/files", status_code=303)


app = Gate(Starlette(routes=[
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
], exception_handlers={HTTPException: base.http_error, Exception: base.server_error}))
