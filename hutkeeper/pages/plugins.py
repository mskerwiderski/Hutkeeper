"""Plugins: installed against newest, and updating."""

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse

from .. import auth, plugins
from .base import FOLD_ALL, FOLD_SCRIPT, ago, back, denied, esc, flash_of, fold_button, guard, live, page, who


# --- plugins ------------------------------------------------------------------

def plugins_page(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    ps = plugins.installed()
    rows = "".join(
        f'<tr data-name="{esc(p.id)}"><td class="title" data-fold-head>{fold_button(p.name)}<b>{esc(p.name)}</b>'
        + ('' if p.enabled else ' <span class="badge muted">disabled</span>')
        + (f'<div class="small muted about">{esc(p.description)}</div>' if p.description else '') + '</td>'
        f'<td class="muted" data-label="Market">{esc(p.marketplace)}</td>'
        f'<td class="mono" data-label="Installed">{"–" if p.marketplace == "builtin" else esc(p.version)}</td>'
        f'<td class="mono" data-label="Latest">{esc(p.latest or "–")}</td>'
        f'<td class="state">' + ('<span class="badge warn">update</span>' if p.outdated else
                   '<span class="badge ok">current</span>' if p.latest else
                   # synced: comes with the claude.ai account, Anthropic keeps it current
                   '<span class="badge muted">from account</span>' if p.marketplace == "synced" else
                   # part of Claude Code itself: no version of its own
                   '<span class="badge muted">built in</span>' if p.marketplace == "builtin" else
                   '<span class="badge muted">unknown</span>') +
        f'</td><td class="small muted" data-label="Updated">{ago(p.updated)}</td></tr>' for p in ps)
    table = ('<div class="tablewrap"><table class="cards" data-fold="plugins"><thead><tr><th>Plugin</th><th>Marketplace</th>'
             '<th>Installed</th><th>Latest</th><th></th><th>Updated</th></tr></thead>'
             f'<tbody>{rows}</tbody></table></div>' if ps else
             '<div class="empty">No plugins installed.</div>')
    mps = "".join(f'<li><b>{esc(m.name)}</b> <span class="muted">{esc(m.repo)} · '
                  f'fetched {ago(m.updated)}</span></li>' for m in plugins.marketplaces())
    buttons = ""
    if auth.can_operate(role):
        n = sum(p.outdated for p in ps)
        buttons = (
            '<form method="post" action="/plugins/refresh" class="inline">'
            '<button class="btn-ghost">Check for updates</button></form>'
            '<form method="post" action="/plugins/update" class="inline" data-confirm="'
            "Update all plugins? Remote Control restarts in every project where no session"
            " is at work - idle sessions come back with their history; the others are marked"
            " for a restart.\">"
            f'<button{"" if n else " class=btn-ghost"}>Update all'
            f'{f" ({n})" if n else ""}</button></form>')
    if ps:
        buttons = FOLD_ALL + buttons
    body = live(f'<div class="tablehead"><h1>Plugins</h1><div class="actions">{buttons}</div></div>{table}'
                f'<h2>Marketplaces</h2><ul class="plain">{mps}</ul>'
                '<p class="hint">"Latest" is the version in the local copy of the marketplace - '
                '"Check for updates" fetches it first.</p>') + FOLD_SCRIPT
    return page("Plugins", body, login, here="/plugins", flash=flash_of(request))


async def plugins_refresh(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    ok, out = await run_in_threadpool(plugins.refresh)
    return back("/plugins", "Marketplaces fetched." if ok else f"Fetching failed: {out}")


async def plugins_update(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    log = await run_in_threadpool(plugins.update_all)
    return back("/plugins", "\n".join(log))
