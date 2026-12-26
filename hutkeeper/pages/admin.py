"""Admin (owner only): Claude's login, who may use Hutkeeper, settings."""

import re
import time

from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

from .. import auth, claudeenv, config, manage, outside, projects
from .account import when
from .base import back, confirm_attr, esc, flash_of, live, owner_action, owner_page, page, who
from .overview import reconnect_button


# --- who may use Hutkeeper -----------------------------------------------------

ROLE_TEXT = {"owner": "owner - everything, also Admin", "operate": "operate - everything except Admin",
             "view": "view - look only"}


def _roles(current: str, label: str, auto: str = "") -> str:
    opts = "".join(f'<option value="{r}"{" selected" if r == current else ""}>{ROLE_TEXT[r]}</option>'
                   for r in auth.ROLES)
    return f'<select name="role" aria-label="{esc(label)}"{auto}>{opts}</select>'


def _signs_in(a: auth.Account) -> str:
    """How an account gets in, or why it does not."""
    if a.blocked:
        return '<span class="badge danger">blocked</span>'
    ways = ([f"{a.passkeys} passkey{'s' if a.passkeys > 1 else ''}"] if a.passkeys else []) + (
        ["password"] if a.password else [])
    if ways:
        return esc(" · ".join(ways))
    if a.link:
        return f'<span class="badge warn">link open</span> <span class="small muted">{left(a.link)} left</span>'
    return '<span class="badge warn">link ended</span>'


def left(until: float) -> str:
    hours = max(0.0, until - time.time()) / 3600
    return f"{hours:.0f} h" if hours >= 1 else f"{hours * 60:.0f} min"


def _account_row(a: auth.Account, mine: bool) -> str:
    who_ = f'<input type="hidden" name="name" value="{esc(a.name)}">'

    def button(action: str, label: str, ask: str, extra: str = "") -> str:
        return (f'<form method="post" action="/admin/account/{action}" class="inline" {confirm_attr(ask)}>'
                f'{who_}{extra}<button class="btn-ghost btn-sm">{label}</button></form>')

    role = (f'<span class="badge">{a.role}</span>' if mine else
            f'<form method="post" action="/admin/account/role" class="inline">{who_}'
            f'{_roles(a.role, f"Role of {a.name}", AUTO)}</form>')
    buttons = "" if mine else (
        button("reset", "New link", f"Give {a.name} a new link? Passkeys, password and sessions of {a.name} end now.")
        + (button("block", "Unblock", f"Let {a.name} in again?", '<input type="hidden" name="on" value="0">')
           if a.blocked else
           button("block", "Block", f"Block {a.name}? Signed out everywhere at once.",
                  '<input type="hidden" name="on" value="1">'))
        + button("delete", "Delete", f"Delete the account {a.name}? Projects and files stay."))
    return (f'<tr><td class="title"><b>{esc(a.name)}</b>{" <span class=muted>(you)</span>" if mine else ""}</td>'
            f'<td class="role" data-label="Role">{role}</td>'
            f'<td data-label="Sign-in">{_signs_in(a)}</td>'
            f'<td class="small muted" data-label="Last seen">{when(a.seen)}</td>'
            f'<td class="outside" data-label="Outside"><form method="post" action="/admin/account/outside" '
            f'class="inline">{who_}<label class="checkbox switch"><input type="checkbox" name="on" value="1"'
            f'{" checked" if a.outside else ""}{AUTO}> <span>{"allowed" if a.outside else "no"}</span></label>'
            f'</form></td><td class="actions"><div class="rowbtns">{buttons}</div></td></tr>')


def _accounts_section(login: str) -> str:
    rows = "".join(_account_row(a, a.name == login) for a in auth.accounts())
    return f"""<section class="admin-section" id="accounts">
<div class="tablehead"><h2>Accounts</h2></div>
<div class="tablewrap"><table class="cards"><thead><tr><th>Account</th><th>Role</th><th>Signs in with</th>
<th>Last seen</th><th title="May also sign in to Files from outside, with the same role">Files from outside</th>
<th></th></tr></thead><tbody>{rows}</tbody></table></div>
<form method="post" action="/admin/account/create" class="card addlogin"><div class="form-grid">
<label>New account<input name="name" required autocomplete="off" autocapitalize="off" spellcheck="false"
 placeholder="anna"></label>
<label>Role{_roles("view", "Role of the new account")}</label><button>Create…</button></div></form>
<p class="section-note">You get a link to pass on; with it the person sets up a passkey or a password. Whoever
<b>operates</b> Hutkeeper can do through Claude what your Linux user can do here - only let in people you would
give a shell. Everybody locked out? In the terminal: <span class="mono">hutkeeper reset-access &lt;name&gt;</span></p>
</section>"""


def admin_page(request: Request) -> HTMLResponse:
    login, bad = owner_page(request)
    if bad:
        return bad
    on = outside.enabled()
    body = f"""<h1>Admin</h1>
<section class="admin-section" id="claude">
<div class="tablehead"><h2>Claude on this machine</h2></div>
{live(claude_cards())}
</section>
{_accounts_section(login)}
<section class="admin-section">
<div class="tablehead"><h2>Settings</h2></div>
<div class="admin-grid">
{tz_card()}
<div class="card">
<h3 class="first">Files from outside</h3>
<p><span class="badge {"ok" if on else "muted"}">{"on" if on else "off"}</span>
<span class="mono small">{esc(config.outside_host())}</span></p>
<p class="muted small">Files on the internet for a computer that cannot reach Hutkeeper. It shows a code,
and an account allowed above lets it in from here.</p>
<div class="actions"><a class="btn" href="/outside">Manage</a></div></div>
</div></section>"""
    return page("Admin", body, login, here="/admin", flash=flash_of(request))


def _link_page(request: Request, login: str, name: str, token: str) -> HTMLResponse:
    """Shows a one-time link, this once: only its hash is kept."""
    base = config.url() or f"{request.url.scheme}://{request.headers.get('host', '')}"
    link = f"{base}/welcome/{token}"
    response = page("Link", f"""<div class="card narrow signin"><h1>Link for {esc(name)}</h1>
<p>Pass it on to {esc(name)} and nobody else: whoever opens it first gets the account.</p>
<input readonly class="mono" value="{esc(link)}" aria-label="Link" onfocus="this.select()">
<div class="actions"><button type="button" data-copy="{esc(link)}">Copy</button>
<a class="btn-ghost" href="/admin">Back to admin</a></div>
<p class="hint">It works once, for {auth.LINK_HOURS} hours, and is shown only now. Lost it? "New link" under
Admin makes another.</p></div>""", login, here="/admin")
    response.headers["Cache-Control"] = "no-store"
    return response


async def account_action(request: Request):
    """Create, role, outside, block, delete, reset - all of them decide who
    gets in, so all of them want a fresh confirmation."""
    login, form, bad = await owner_action(request, fresh=True)
    if bad:
        return bad
    action, name = request.path_params["action"], str(form.get("name", "")).strip().lower()
    on = form.get("on") == "1"
    if action in ("create", "reset"):
        if action == "reset" and name == login:
            return back("/admin", "Not allowed on yourself - your own passkeys and password are under Account.")
        problem, token = auth.create(name, str(form.get("role", ""))) if action == "create" else auth.reset_access(name)
        return back("/admin", problem) if problem else _link_page(request, login, name, token)
    if name == login and action != "outside":
        return back("/admin", "Not allowed on yourself - another owner can do that.")
    if action == "role":
        _, msg = auth.set_role(name, str(form.get("role", "")))
    elif action == "outside":
        _, msg = auth.set_outside(name, on)
    elif action == "block":
        _, msg = auth.set_blocked(name, on)
    elif action == "delete":
        _, msg = auth.delete(name)
    else:
        raise HTTPException(404)
    return back("/admin", msg)


# a role picked in the table counts at once
AUTO = ' onchange="this.form.requestSubmit()"'


def claude_cards() -> str:
    """Admin: Claude's login on this machine and what lost the app, with the two fixes -
    sign in again (in the page) and Reconnect."""
    s, out = projects.auth_status(), projects.logged_out()
    days, when, first = projects.expires_in_days(), projects.login_expires(), projects.first_start_open()
    if out:
        state = '<span class="badge danger">not signed in</span>'
        who_ = '<p class="muted small">Running Remote Controls keep going, but nothing new can start.</p>'
    elif s.get("loggedIn"):
        soon = days is not None and days <= projects.EXPIRY_WARN_DAYS
        state = f'<span class="badge {"warn" if soon else "ok"}">signed in</span>'
        if first:
            state = '<span class="badge danger">first questions open</span>'
        rows = [("Account", esc(s.get("email", "–"))),
                ("Plan", esc(" · ".join(str(x) for x in (s.get("subscriptionType"), s.get("planTier")) if x) or "–")),
                ("Valid until", f'{when.astimezone():%-d %b %Y, %H:%M} · {max(days, 0):.0f} d' if when and days is not None
                 else "–")]
        who_ = '<dl class="facts">' + "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows) + "</dl>"
    else:
        state = '<span class="badge muted">unknown</span>'
        who_ = '<p class="muted small">claude auth status gave no clear answer.</p>'
    why = ('Claude is signed in, but was never started in a terminal here and still has its first questions. '
           'Until they are answered no session comes back after a restart. It takes a minute.' if first else
           'When it runs out, every session loses the app. Sign in here: '
           'Claude shows a link, you sign in there and paste the code back.')
    label = "Answer Claude\'s first questions…" if first else "Sign in…" if out else "Sign in again…"
    login_card = (f'<div class="card"><h3 class="first">Login {state}</h3>{who_}'
                  f'<p class="muted small">{why}</p>'
                  '<div class="actions"><form method="post" action="/admin/login/start" class="inline">'
                  f'<button{"" if out or first else " class=btn-ghost"}>{label}</button></form></div></div>')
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
    fix = ('<button class="btn-ghost" disabled title="First see to Claude\'s login">Reconnect</button>' if out or first else
           reconnect_button("/admin", "Reconnect", "" if bad else "btn-ghost"))
    conn_card = (f'<div class="card"><h3 class="first">Connection to the app {state}</h3>{listing}'
                 '<p class="muted small">Reconnect restarts what lost the app, the clean way (systemd): '
                 'sessions come back with their history as new sessions in the app.</p>'
                 f'<div class="actions">{fix}</div></div>')
    return f'<div class="admin-grid">{login_card}{conn_card}</div>'


async def admin_reconnect(request: Request):
    login, form, bad = await owner_action(request)
    if bad:
        return bad
    to = "/" if form.get("back") == "/" else "/admin"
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
      state.textContent = d.done ? 'done' : d.running ? 'waiting for you' : 'ended';
      state.className = 'badge ' + (d.done ? 'ok' : d.running ? 'warn' : 'muted');
      const html = d.links.map(u => `<a class="btn" href="${u.replace(/"/g, '&quot;')}" target="_blank"
        rel="noopener noreferrer">Open the sign-in page</a>`).join('');
      if (html !== shown) links.innerHTML = shown = html;
      if (d.done)  // close it, back to Admin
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
    first = manage.login_asks_first()
    questions = ('<li><b>Claude\'s first questions</b>: how it shows colours, then its security notes. Read them and '
                 'answer with the keys below the terminal; the page closes by itself after the last one.</li>'
                 if first else "")
    keys = ('<form method="post" action="/admin/login/key" class="keys">' + "".join(
        f'<button class="btn-ghost" name="key" value="{k}">{label}</button>'
        for k, label in (("up", "↑"), ("down", "↓"), ("enter", "Enter"))) + "</form>" if first else "")
    body = f"""<div class="tablehead"><h1>Sign Claude in</h1>
<span id="term-state" class="badge muted">…</span></div>
<ol class="setup steps"><li><b>Open the sign-in page</b> - it opens in a new tab; sign in with Claude's account.</li>
<li>It shows a <b>code</b>: copy it and paste it below.</li>
{questions}<li>Done when the terminal says so - Reconnect then brings back what lost the app.</li></ol>
<div class="actions" id="login-links"></div>
<form method="post" action="/admin/login/code" class="card narrow stack codeform">
<label>Code from the sign-in page<input name="code" required autocomplete="off" autocapitalize="off"
 spellcheck="false" placeholder="paste it here"></label>
<div class="actions"><button>Send code</button></div></form>
<pre class="term" id="term">{esc(manage.login_screen())}</pre>{keys}
<div class="actions"><form method="post" action="/admin/login/cancel" class="inline">
<button class="btn-ghost">Close</button></form></div>
<p class="hint">This is Claude in a terminal on this machine. Hutkeeper passes on only the code you paste
and the keys you click; the terminal ends by itself after {manage.LOGIN_MAX // 60} minutes.</p>{LOGIN_JS}"""
    return page("Sign Claude in", body, login, here="/admin", flash=flash_of(request))


def admin_login_screen(request: Request) -> JSONResponse:
    login, role = who(request)
    if role != "owner":
        return JSONResponse({"error": "no access"}, status_code=403)
    screen = manage.login_screen()
    projects.forget_auth()
    return JSONResponse({"running": manage.login_running(), "screen": screen,
                         "links": sorted(set(re.findall(r"https://[^\s\"'<>]+", screen))),
                         "done": manage.login_done(screen)})


async def admin_login_start(request: Request):
    login, form, bad = await owner_action(request, fresh=True)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(manage.login_start)
    return back("/admin/login" if ok else "/admin", msg)


async def admin_login_code(request: Request):
    login, form, bad = await owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(manage.login_code, str(form.get("code", "")))
    return back("/admin/login", "Code sent - watch the terminal." if ok else msg)


async def admin_login_key(request: Request):
    login, form, bad = await owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(manage.login_key, str(form.get("key", "")))
    return back("/admin/login", "" if ok else msg)


async def admin_login_cancel(request: Request):
    login, form, bad = await owner_action(request)
    if bad:
        return bad
    ok, msg = await run_in_threadpool(manage.login_cancel)
    if not projects.logged_out() and projects.auth_status().get("loggedIn"):
        msg = ("Claude is signed in, but its first questions are still open." if projects.first_start_open()
               else "Claude is signed in. Reconnect brings back what lost the app.")
    return back("/admin", msg)


def tz_card() -> str:
    """Claude's time zone - for every session on this machine, not per account."""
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
    login, form, bad = await owner_action(request)
    if bad:
        return bad
    ok, msg = claudeenv.set_zone(str(form.get("zone", "")))
    return back("/admin", msg)
