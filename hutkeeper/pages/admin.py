"""Admin (owner only): Claude's login, who may use Hutkeeper, settings."""

import re

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from .. import auth, claudeenv, config, manage, outside, projects
from .base import back, confirm_attr, denied, esc, guard, live, owner_page, page, refused, who
from .overview import reconnect_button


# --- admin: who may use Hutkeeper (owner only) -------------------------------

ROLE_TEXT = {"operate": "operate - everything except Admin", "view": "view - look only"}


def admin_page(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    if role != "owner":
        return refused("Only the owner manages logins.", login)
    users, out = auth.load_users(), auth.outside_logins()

    def role_select(current: str, label: str) -> str:
        opts = "".join(f'<option value="{r}"{" selected" if r == current else ""}>{ROLE_TEXT[r]}</option>'
                       for r in auth.ROLES)
        return f'<select name="role" aria-label="{esc(label)}"{AUTO}>{opts}</select>'

    rows = (f'<tr><td class="title"><b>{esc(auth.OWNER)}</b><div class="small muted">set in config.env</div></td>'
            '<td class="state"><span class="badge">owner</span></td>'
            '<td class="outside" data-label="Outside"><span class="badge ok">always</span></td>'
            '<td class="actions"></td></tr>')

    def role_cell(u: str, r: str) -> str:
        return (f'<form method="post" action="/admin/set" class="inline">'
                f'<input type="hidden" name="login" value="{esc(u)}">{role_select(r, f"Role of {u}")}</form>')

    rows += "".join(
        f'<tr><td class="title"><b>{esc(u)}</b></td>'
        f'<td class="role" data-label="Role">{role_cell(u, r)}</td>'
        f'<td class="outside" data-label="Outside"><form method="post" action="/admin/outside" class="inline">'
        f'<input type="hidden" name="login" value="{esc(u)}"><label class="checkbox switch">'
        f'<input type="checkbox" name="on" value="1"{" checked" if u in out else ""} '
        f'onchange="this.form.requestSubmit()"> <span>{"allowed" if u in out else "no"}</span></label></form></td>'
        + (f'<td class="actions"><form method="post" action="/admin/remove" class="inline" '
           f'{confirm_attr(f"Remove {u}?")}>'
           f'<input type="hidden" name="login" value="{esc(u)}">'
           f'<button class="btn-ghost btn-sm">Remove</button></form></td></tr>')
        for u, r in sorted(users.items()))
    on = outside.enabled()
    body = f"""<h1>Admin</h1>
<section class="admin-section" id="claude">
<div class="tablehead"><h2>Claude on this machine</h2></div>
{live(claude_cards())}
</section>
<section class="admin-section">
<div class="tablehead"><h2>Logins</h2></div>
<div class="tablewrap"><table class="cards"><thead><tr><th>Tailnet login</th><th>Role</th>
<th title="May also sign in to Files from outside the tailnet, with the same role">Files from outside</th>
<th></th></tr></thead><tbody>{rows}</tbody></table></div>
{login_source()}
</section>
<section class="admin-section">
<div class="tablehead"><h2>Settings</h2></div>
<div class="admin-grid">
{tz_card()}
<div class="card">
<h3 class="first">Files from outside</h3>
<p><span class="badge {"ok" if on else "muted"}">{"on" if on else "off"}</span>
<span class="mono small">{esc(config.outside_host())}</span></p>
<p class="muted small">Files on the internet for a computer without Tailscale. A browser there names a
login allowed above, and that login lets it in from Hutkeeper in the tailnet.</p>
<div class="actions"><a class="btn" href="/outside">Manage</a></div></div>
</div></section>"""
    return page("Admin", body, login, here="/admin", flash=request.query_params.get("msg", ""))


# a role picked in the table counts at once
AUTO = ' onchange="this.form.requestSubmit()"'


def claude_cards() -> str:
    """Admin: Claude's login on this machine and what lost the app, with the two fixes -
    sign in again (in the page) and Reconnect."""
    s, out = projects.auth_status(), projects.logged_out()
    days, when = projects.expires_in_days(), projects.login_expires()
    if out:
        state = '<span class="badge danger">not signed in</span>'
        who_ = '<p class="muted small">Running Remote Controls keep going, but nothing new can start.</p>'
    elif s.get("loggedIn"):
        soon = days is not None and days <= projects.EXPIRY_WARN_DAYS
        state = f'<span class="badge {"warn" if soon else "ok"}">signed in</span>'
        rows = [("Account", esc(s.get("email", "–"))),
                ("Plan", esc(" · ".join(str(x) for x in (s.get("subscriptionType"), s.get("planTier")) if x) or "–")),
                ("Valid until", f'{when.astimezone():%-d %b %Y, %H:%M} · {max(days, 0):.0f} d' if when and days is not None
                 else "–")]
        who_ = '<dl class="facts">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"
    else:
        state = '<span class="badge muted">unknown</span>'
        who_ = '<p class="muted small">claude auth status gave no clear answer.</p>'
    login_card = (f'<div class="card"><h3 class="first">Login {state}</h3>{who_}'
                  '<p class="muted small">When it runs out, every session loses the app. Sign in here: '
                  'Claude shows a link, you sign in there and paste the code back.</p>'
                  '<div class="actions"><form method="post" action="/admin/login/start" class="inline">'
                  f'<button{"" if out else " class=btn-ghost"}>{"Sign in…" if out else "Sign in again…"}'
                  '</button></form></div></div>')
    ps = projects.all_projects()
    running = sum(p.remote.active for p in ps)
    bad = []
    for p in ps:
        r = p.remote
        if r.looping:
            bad.append(f"<li><b>{esc(p.name)}</b> - Remote Control keeps restarting</li>")
        elif r.enabled and not r.active:
            bad.append(f"<li><b>{esc(p.name)}</b> - Remote Control stopped</li>")
        elif r.state in projects.DOWN:
            bad.append(f"<li><b>{esc(p.name)}</b> - Remote Control {esc(r.state.lower())}</li>")
        bad += [f"<li><b>{esc(p.name)}</b> - {esc(t)} not connected</li>" for t in r.unconnected]
    state = (f'<span class="badge danger">{len(bad)} lost</span>' if bad else '<span class="badge ok">all connected</span>')
    listing = (f'<ul class="lostlist">{"".join(bad)}</ul>' if bad else
               f'<p class="muted small">{running} Remote Control(s) running, every session reaches the app.</p>')
    fix = ('<button class="btn-ghost" disabled title="Sign in first">Reconnect</button>' if out else
           reconnect_button("/admin", "Reconnect", "" if bad else "btn-ghost"))
    conn_card = (f'<div class="card"><h3 class="first">Connection to the app {state}</h3>{listing}'
                 '<p class="muted small">Reconnect restarts what lost the app, the clean way (systemd): '
                 'sessions come back with their history as new sessions in the app.</p>'
                 f'<div class="actions">{fix}</div></div>')
    return f'<div class="admin-grid">{login_card}{conn_card}</div>'


async def admin_reconnect(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner reconnects.", login)
    to = "/" if (await request.form()).get("back") == "/" else "/admin"
    ok, msg = await run_in_threadpool(projects.reconnect)
    return back(to, msg)

LOGIN_JS = """<script>
RC.page(signal => {
  const box = document.getElementById('term'), links = document.getElementById('login-links');
  const state = document.getElementById('term-state');
  let shown = '';
  async function poll() {
    try {
      const r = await fetch('/admin/login/screen', {credentials: 'same-origin', cache: 'no-store', signal});
      const d = await r.json();
      box.textContent = d.screen || (d.running ? '' : '(the sign-in has ended)');
      box.scrollTop = box.scrollHeight;
      state.textContent = d.signed_in ? 'signed in' : d.running ? 'waiting for you' : 'ended';
      state.className = 'badge ' + (d.signed_in ? 'ok' : d.running ? 'warn' : 'muted');
      const html = d.links.map(u => `<a class="btn" href="${u.replace(/"/g, '&quot;')}" target="_blank"
        rel="noopener noreferrer">Open the sign-in page</a>`).join('');
      if (html !== shown) links.innerHTML = shown = html;
      if (d.signed_in && d.screen.includes('[sign-in ended]'))  // done: close it, back to Admin
        RC.go('/admin/login/cancel', {method: 'POST', body: new URLSearchParams()});
    } catch (e) { /* keep the last screen */ }
  }
  poll(); RC.every(1500, poll);
});
</script>"""


def admin_login_page(request: Request) -> HTMLResponse:
    login, bad = owner_page(request)
    if bad:
        return bad
    if not manage.login_running():
        return back("/admin", "No sign-in running - start it under Claude on this machine.")
    body = f"""<div class="tablehead"><h1>Sign Claude in</h1>
<span id="term-state" class="badge muted">…</span></div>
<ol class="setup steps"><li><b>Open the sign-in page</b> - it opens in a new tab; sign in with Claude's account.</li>
<li>It shows a <b>code</b>: copy it and paste it below.</li>
<li>Done when the terminal says so - Reconnect then brings back what lost the app.</li></ol>
<div class="actions" id="login-links"></div>
<form method="post" action="/admin/login/code" class="card narrow stack codeform">
<label>Code from the sign-in page<input name="code" required autocomplete="off" autocapitalize="off"
 spellcheck="false" placeholder="paste it here"></label>
<div class="actions"><button>Send code</button></div></form>
<pre class="term" id="term"></pre>
<div class="actions"><form method="post" action="/admin/login/cancel" class="inline">
<button class="btn-ghost">Close</button></form></div>
<p class="hint">This is <span class="mono">claude auth login</span> in a terminal on this machine. Hutkeeper passes
on only the code you paste; the terminal ends by itself after {manage.LOGIN_MAX // 60} minutes.</p>{LOGIN_JS}"""
    return page("Sign Claude in", body, login, here="/admin", flash=request.query_params.get("msg", ""))


def admin_login_screen(request: Request) -> JSONResponse:
    login, role = who(request)
    if role != "owner":
        return JSONResponse({"error": "no access"}, status_code=403)
    screen = manage.login_screen()
    projects.forget_auth()
    return JSONResponse({"running": manage.login_running(), "screen": screen,
                         "links": sorted(set(re.findall(r"https://[^\s\"'<>]+", screen))),
                         "signed_in": not projects.logged_out() and bool(projects.auth_status().get("loggedIn"))})


async def admin_login_start(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner signs Claude in.", login)
    ok, msg = await run_in_threadpool(manage.login_start)
    return back("/admin/login" if ok else "/admin", msg)


async def admin_login_code(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner signs Claude in.", login)
    ok, msg = await run_in_threadpool(manage.login_code, str((await request.form()).get("code", "")))
    return back("/admin/login", "Code sent - watch the terminal." if ok else msg)


async def admin_login_cancel(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner signs Claude in.", login)
    ok, msg = await run_in_threadpool(manage.login_cancel)
    if not projects.logged_out() and projects.auth_status().get("loggedIn"):
        msg = "Claude is signed in. Reconnect brings back what lost the app."
    return back("/admin", msg)


def login_source() -> str:
    """Below the logins: add one, and what a login is."""
    outside_note = ("<b>Files from outside</b> lets the login also use Files from a computer"
                    " without Tailscale, with the same role.")
    return ('<form method="post" action="/admin/set" class="card addlogin">'
            '<div class="form-grid">'
            '<label>Add a login<input name="login" required autocomplete="off" autocapitalize="off"'
            ' spellcheck="false" placeholder="name@example.com"></label>'
            '<label>Role<select name="role" aria-label="Role of the new login">'
            + "".join(f'<option value="{r}"{" selected" if r == "view" else ""}>{ROLE_TEXT[r]}</option>'
                      for r in auth.ROLES)
            + '</select></label><button>Add</button></div></form>'
            f'<p class="section-note">A login is what the tailnet calls the person (Tailscale admin console'
            f' → Users); someone without access sees theirs on the "No access" page. Whether they reach'
            f' this machine at all is up to the Tailscale access policy - Hutkeeper only decides what they may do'
            f' here: <b>view</b> looks, <b>operate</b> does everything but Admin. {outside_note}'
            f' Stored in <span class="mono">{esc(auth.users_file())}</span>.</p>')


def tz_card() -> str:
    """Claude's time zone - for every session on this machine, not per login."""
    current, own = claudeenv.zone() or "", claudeenv.machine_zone()
    opts = f'<option value=""{"" if current else " selected"}>The machine\'s own zone ({esc(own)})</option>'
    opts += "".join(f'<option{" selected" if z == current else ""}>{esc(z)}</option>'
                    for z in claudeenv.zones())
    return f"""<form method="post" action="/admin/timezone" class="card">
<h3 class="first">Claude's time zone</h3>
<div class="row"><select name="zone" aria-label="Claude's time zone">{opts}</select><button>Save</button></div>
<p class="muted small">The zone every Claude session on this machine runs in - the date and times Claude knows,
its tools and git. Takes effect when Remote Control for a project restarts; until then the project is
marked ● on Projects. Stored in <span class="mono">{esc(claudeenv.env_file())}</span>.</p>
</form>"""


async def admin_timezone(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner sets Claude's time zone.", login)
    ok, msg = claudeenv.set_zone(str((await request.form()).get("zone", "")))
    return back("/admin", msg)


async def admin_set(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner manages logins.", login)
    form = await request.form()
    ok, msg = auth.set_user(str(form.get("login", "")), str(form.get("role", "")))
    return back("/admin", msg)


async def admin_outside(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner manages logins.", login)
    form = await request.form()
    ok, msg = auth.set_outside(str(form.get("login", "")), form.get("on") == "1")
    return back("/admin", msg)


async def admin_remove(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    if auth.role_of(login) != "owner":
        return refused("Only the owner manages logins.", login)
    ok, msg = auth.remove_user(str((await request.form()).get("login", "")))
    return back("/admin", msg)
