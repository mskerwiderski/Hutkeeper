"""Stands in front of every page (pure ASGI, around the whole app in web.py).

Who a request is comes from the session cookie only. Without a session
nothing answers but signing in, setting up, a one-time link and the styles -
whatever a page itself checks or forgets to. And nothing that is not a plain
read is taken from anywhere but our own pages: the browser sends the cookie
along no matter who made it ask. Files from outside have a gate of their own
(outside_web.py).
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


def is_open(path: str) -> bool:
    """What a browser that is not signed in may reach."""
    return path in ("/signin", "/setup") or path.startswith(("/signin/", "/welcome/", "/static/"))


def _small(request: Request) -> bool:
    length = request.headers.get("content-length", "0")
    return "transfer-encoding" not in request.headers and length.isdigit() and int(length) <= MAX_OPEN


class Gate:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        token = request.cookies.get(base.cookie_name(request), "")
        session, renew = await run_in_threadpool(auth.session_of, token, base.client_ip(request))
        scope["hutkeeper.session"] = session
        scope["hutkeeper.login"] = session.account if session else None
        renewed = base.session_cookie(request, token) if renew else None

        async def guarded(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                have = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in HEADERS if k not in have]
                # not over a cookie the page itself sets (signing out)
                if renewed and b"set-cookie" not in have:
                    headers.append((b"set-cookie", renewed.encode()))
                message["headers"] = headers
            await send(message)

        response = None
        read = scope["method"] in ("GET", "HEAD")
        if not read and not base.same_origin(request):
            response = base.refused("This action did not come from a Hutkeeper page.", scope["hutkeeper.login"])
        elif session is None and not is_open(scope["path"]):
            if not read:
                response = base.error_page(None, 401, "Signed out", "Sign in again, then repeat it.")
            elif auth.needs_setup():
                response = RedirectResponse("/setup", status_code=303)
            else:
                query = scope["query_string"].decode("latin-1")
                here = quote(scope["path"]) + (f"?{query}" if query else "")
                to = "/signin" + ("" if here == "/" else f"?next={quote(here)}")
                response = RedirectResponse(to, status_code=303)
        elif session is None and not read and not _small(request):
            response = base.error_page(None, 413, "Too large", "That is more than signing in needs.")
        await (response or self.app)(scope, receive, guarded)
