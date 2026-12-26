"""Hutkeeper: the routes, and the round that keeps the sessions in step with the app."""

import asyncio
import contextlib
import traceback

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import projects
from .gate import Gate
from .pages.account import (
    account_page, passkey_delete, passkey_make, passkey_new, password_off, password_set, session_end)
from .pages.base import STATIC_DIR, http_error, server_error
from .pages.overview import overview, project_mode, remote_control
from .pages.setup import (
    delete, delete_form, new_create, new_form, trash_empty, trash_page, trash_restore, trust_cancel,
    trust_finish, trust_key, trust_page, trust_screen, trust_start)
from .pages.sessions import (
    session_view, sessions_activate, sessions_delete, sessions_delete_all, sessions_empty,
    sessions_page, sessions_restore)
from .pages.plugins import plugins_page, plugins_refresh, plugins_update
from .pages.files import (
    file_or_folder, files_delete, files_empty, files_mkdir, files_page, files_rename, files_restore,
    files_trash_page, files_trashed, files_upload, files_zip)
from .pages.admin import (
    admin_login_cancel, admin_login_code, admin_login_key, admin_login_page, admin_login_screen, admin_login_start,
    account_action, admin_page, admin_reconnect, admin_timezone)
from .pages.outside import (
    outside_connect, outside_end, outside_funnel, outside_page, outside_switch, signins_allow,
    signins_end, signins_page)
from .pages.signin import (
    confirm_passkey, setup, setup_page, signin_page, signin_passkey, signin_password, signout, welcome_page,
    welcome_passkey, welcome_password)


async def sync_sessions() -> None:
    """Mirrors what the app did with the sessions - active, archived, deleted - and
    brings back the active ones (projects.sync_sessions); what it does goes to the log:
    journalctl --user -u hutkeeper."""
    while True:
        try:
            for line in await run_in_threadpool(projects.sync_sessions):
                print(line, flush=True)
        except Exception:
            traceback.print_exc()
        try:
            for line in await run_in_threadpool(projects.drop_orphans):
                print(line, flush=True)
        except Exception:
            traceback.print_exc()
        try:
            await run_in_threadpool(projects.write_health)
        except Exception:
            traceback.print_exc()
        await asyncio.sleep(projects.KEEP_EVERY)


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    task = asyncio.create_task(sync_sessions())
    yield
    task.cancel()

pages = Starlette(lifespan=lifespan, routes=[
    Route("/signin", signin_page),
    Route("/signin", signin_password, methods=["POST"]),
    Route("/signin/passkey/{step}", signin_passkey, methods=["POST"]),
    Route("/signout", signout, methods=["POST"]),
    Route("/setup", setup_page),
    Route("/setup", setup, methods=["POST"]),
    Route("/welcome/{token}", welcome_page),
    Route("/welcome/{token}", welcome_password, methods=["POST"]),
    Route("/welcome/{token}/passkey/{step}", welcome_passkey, methods=["POST"]),
    Route("/confirm/passkey/{step}", confirm_passkey, methods=["POST"]),
    Route("/account", account_page),
    Route("/account/passkey/new", passkey_new, methods=["POST"]),
    Route("/account/passkey/delete", passkey_delete, methods=["POST"]),
    Route("/account/passkey/{step}", passkey_make, methods=["POST"]),
    Route("/account/password", password_set, methods=["POST"]),
    Route("/account/password/off", password_off, methods=["POST"]),
    Route("/account/session/end", session_end, methods=["POST"]),
    Route("/admin", admin_page),
    Route("/admin/account/{action}", account_action, methods=["POST"]),
    Route("/admin/timezone", admin_timezone, methods=["POST"]),
    Route("/admin/reconnect", admin_reconnect, methods=["POST"]),
    Route("/admin/login", admin_login_page),
    Route("/admin/login/screen", admin_login_screen),
    Route("/admin/login/start", admin_login_start, methods=["POST"]),
    Route("/admin/login/code", admin_login_code, methods=["POST"]),
    Route("/admin/login/key", admin_login_key, methods=["POST"]),
    Route("/admin/login/cancel", admin_login_cancel, methods=["POST"]),
    Route("/outside", outside_page),
    Route("/outside/switch", outside_switch, methods=["POST"]),
    Route("/outside/connect", outside_connect, methods=["POST"]),
    Route("/outside/funnel", outside_funnel, methods=["POST"]),
    Route("/outside/end", outside_end, methods=["POST"]),
    Route("/signins", signins_page),
    Route("/signins/allow", signins_allow, methods=["POST"]),
    Route("/signins/end", signins_end, methods=["POST"]),
    Route("/", overview),
    Route("/project/{name}/rc", remote_control, methods=["POST"]),
    Route("/project/{name}/mode", project_mode, methods=["POST"]),
    Route("/project/{name}/trust", trust_page),
    Route("/project/{name}/trust/screen", trust_screen),
    Route("/project/{name}/trust/start", trust_start, methods=["POST"]),
    Route("/project/{name}/trust/key", trust_key, methods=["POST"]),
    Route("/project/{name}/trust/finish", trust_finish, methods=["POST"]),
    Route("/project/{name}/trust/cancel", trust_cancel, methods=["POST"]),
    Route("/sessions/delete", sessions_delete_all, methods=["POST"]),
    Route("/project/{name}/sessions", sessions_page),
    Route("/project/{name}/sessions/delete", sessions_delete, methods=["POST"]),
    Route("/project/{name}/sessions/empty", sessions_empty, methods=["POST"]),
    Route("/project/{name}/sessions/restore", sessions_restore, methods=["POST"]),
    Route("/project/{name}/sessions/activate", sessions_activate, methods=["POST"]),
    Route("/project/{name}/sessions/{sid}", session_view),
    Route("/project/{name}/delete", delete_form),
    Route("/project/{name}/delete", delete, methods=["POST"]),
    Route("/new", new_form),
    Route("/new", new_create, methods=["POST"]),
    Route("/trash", trash_page),
    Route("/trash/restore", trash_restore, methods=["POST"]),
    Route("/trash/empty", trash_empty, methods=["POST"]),
    Route("/plugins", plugins_page),
    Route("/plugins/refresh", plugins_refresh, methods=["POST"]),
    Route("/plugins/update", plugins_update, methods=["POST"]),
    Route("/files", files_page),
    Route("/files/-/upload", files_upload, methods=["POST"]),
    Route("/files/-/zip", files_zip, methods=["POST"]),
    Route("/files/-/delete", files_delete, methods=["POST"]),
    Route("/files/-/rename", files_rename, methods=["POST"]),
    Route("/files/-/mkdir", files_mkdir, methods=["POST"]),
    Route("/files/-/trash", files_trash_page),
    Route("/files/-/trash/{project}/{stamp}", files_trashed),
    Route("/files/-/restore", files_restore, methods=["POST"]),
    Route("/files/-/empty", files_empty, methods=["POST"]),
    Route("/files/{path:path}", file_or_folder),
    Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
], exception_handlers={HTTPException: http_error, Exception: server_error})

app = Gate(pages)
