"""Stands in front of every page (pure ASGI, around the whole app in web.py).

Who a request is comes from the session cookie only. Without a session
nothing answers but signing in, setting up, a one-time link and the styles -
whatever a page itself checks or forgets to. And nothing that is not a plain
read is taken from anywhere but our own pages: the browser sends the cookie
along no matter who made it ask. Files from outside have the same gate with
other sessions and another door (outside_web.OutsideGate).
"""

from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import RedirectResponse

from . import auth
from .pages import base

HEADERS = [(b"x-frame-options", b"DENY"), (b"referrer-policy", b"same-origin"),
           (b"x-content-type-options", b"nosniff"), (b"content-security-policy", b"frame-ancestors 'none'")]


MAX_OPEN = 64 * 1024      # what somebody not signed in may send: a form or a passkey
MAX_FORM = 4 * 1024 ** 2  # ... and somebody signed in: a long list of files. Forms are read into memory.
UPLOAD = "/files/-/upload"  # goes to the disk as it comes, and looks at the room there itself


def _small(request: Request, limit: int) -> bool:
    length = request.headers.get("content-length", "0")
    return "transfer-encoding" not in request.headers and length.isdigit() and int(length) <= limit


class Gate:
    keep_nothing = False    # tells the browser to cache no page and no file

    def __init__(self, app) -> None:
        self.app = app

    def is_open(self, path: str) -> bool:
        """What a browser that is not signed in may reach."""
        return path in ("/signin", "/setup") or path.startswith(("/signin/", "/welcome/", "/static/"))

    def door(self) -> str:
        """Where a browser that is not signed in has to go."""
        return "/setup" if auth.needs_setup() else "/signin"

    def identify(self, request: Request) -> str | None:
        """Puts into the scope who this is; a Set-Cookie if it wants renewing."""
        token = request.cookies.get(base.cookie_name(request), "")
        session, renew = auth.session_of(token, base.client_ip(request))
        request.scope["hutkeeper.session"] = session
        request.scope["hutkeeper.login"] = session.account if session else None
        return base.session_cookie(request, token) if renew else None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        renewed = await run_in_threadpool(self.identify, request)
        login = scope["hutkeeper.login"]

        async def guarded(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                have = {k.lower() for k, _ in headers}
                if self.keep_nothing and not scope["path"].startswith("/static/"):
                    headers = [h for h in headers if h[0].lower() != b"cache-control"] + [(b"cache-control", b"no-store")]
                headers += [(k, v) for k, v in HEADERS if k not in have]
                # not over a cookie the page itself sets (signing out)
                if renewed and b"set-cookie" not in have:
                    headers.append((b"set-cookie", renewed.encode()))
                message["headers"] = headers
            await send(message)

        response = None
        read = scope["method"] in ("GET", "HEAD")
        if not read and not base.same_origin(request):
            response = base.refused("This action did not come from a Hutkeeper page.", login)
        elif login is None and not self.is_open(scope["path"]):
            if not read:
                response = base.error_page(None, 401, "Signed out", "Sign in again, then repeat it.")
            else:
                query = scope["query_string"].decode("latin-1")
                here = quote(scope["path"]) + (f"?{query}" if query else "")
                to = self.door()
                if here != "/" and to != "/setup":
                    to += f"?next={quote(here)}"
                response = RedirectResponse(to, status_code=303)
        elif not read and scope["path"] != UPLOAD and not _small(request, MAX_FORM if login else MAX_OPEN):
            response = base.error_page(login, 413, "Too large", "That is more than this page takes.")
        await (response or self.app)(scope, receive, guarded)
