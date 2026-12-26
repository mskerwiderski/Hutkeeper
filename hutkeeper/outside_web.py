"""The outside process: Hutkeeper's Files on the internet, through Funnel
(outside.py). It has the sign-in and the Files pages (pages/files.py) - no projects,
no Remote Control, no trust terminal, no plugins, no admin: what is not
routed here cannot be reached from out there, whatever a request says.

OutsideGate stands in front of all of it: as in gate.py, but with the sessions
from outside. A session of Hutkeeper itself counts for nothing here, nor the
other way round, and a session counts only while its account may still sign in
from outside.

Listens on 127.0.0.1 only (hutkeeper-outside.service); the node
(config.outside_host) or a reverse proxy (config.outside_url) leads to it.
"""

from urllib.parse import quote

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import outside
from .gate import Gate
from .pages import base, files
from .pages.base import esc

COOKIE, ASKED = "__Host-hutkeeper-files", "__Host-hutkeeper-asked"


class OutsideGate(Gate):
    keep_nothing = True     # it may be a computer of others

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


# Asks every 2 s whether the code was typed; the answer then brings the session
# cookie. When its time is over the page shows a new one.
WAIT_JS = """<script>
(() => {
  const wait = document.currentScript.dataset.wait;
  async function ask() {
    try {
      const d = await (await fetch(wait, {credentials: 'same-origin', cache: 'no-store'})).json();
      if (d.to) return location.replace(d.to);
    } catch (e) { /* the network blinked: ask again */ }
    setTimeout(ask, 2000);
  }
  setTimeout(ask, 2000);
})();
</script>"""


def _goal(request: Request) -> str:
    """Where to once in: Files, or the file a link named."""
    to = base.safe_next(request.query_params.get("next", ""))
    return to if to.startswith("/files") else "/files"


def signin_page(request: Request):
    to = _goal(request)
    if request.scope["hutkeeper.login"]:
        return RedirectResponse(to, status_code=303)
    token = request.cookies.get(ASKED, "")
    if not outside.code_of(token):
        token = outside.new_token()
    here = f"/-/signin/wait?next={quote(to)}"
    response = base.page("Sign in", f"""<div class="card narrow signin"><h1>Hutkeeper Files</h1>
{'<p>You are signed out.</p>' if "out" in request.query_params else ''}
<p>Open Hutkeeper on a device where you are signed in, your phone say. There, under
<b>Account → Files from outside</b>, type this code:</p>
<p class="signin-code mono">{esc(outside.code_of(token))}</p>
<p class="muted small">This page then goes on by itself. You stay signed in until the browser closes,
{outside.SESSION_HOURS} hours at the latest. Nothing happens? Then the code was mistyped, or your account may not sign
in from outside: an owner allows it under Admin.</p>
<noscript><p><a class="btn" href="{esc(here)}&amp;go=1">Continue</a></p></noscript></div>
{WAIT_JS.replace("<script>", f'<script data-wait="{esc(here)}">', 1)}""")
    _cookie(response, ASKED, token, max_age=outside.CODE_MINUTES * 60)
    return response


def signin_wait(request: Request):
    """Whether the code was typed - for WAIT_JS, or with ?go as a link without it."""
    token, to = request.cookies.get(ASKED, ""), _goal(request)
    session = outside.enter(token, base.client_ip(request), request.headers.get("user-agent", ""))
    again = f"/-/signin?next={quote(to)}"
    if "go" in request.query_params:
        response = RedirectResponse(to if session else again, status_code=303)
    else:
        response = JSONResponse({"to": to if session else "" if outside.code_of(token) else again})
    if session:
        _cookie(response, COOKIE, session)  # no max-age: it ends with the browser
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
    response = RedirectResponse("/-/signin?out=1", status_code=303)
    _forget(response, COOKIE)
    return response


def home(request: Request):
    return RedirectResponse("/files", status_code=303)


pages = Starlette(routes=[
    Route("/", home),
    Route("/-/signin", signin_page),
    Route("/-/signin/wait", signin_wait),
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
