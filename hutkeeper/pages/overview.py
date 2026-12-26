"""Projects: a card per project, Remote Control and the mode of new sessions."""

import os
import time

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse

from .. import auth, cloud, manage, plugins, projects, transcripts
from .base import (
    FOLD_ALL, FOLD_SCRIPT, LIVE_SCRIPT, SEARCH_ICON, ago, back, denied, esc, flash_of, fold_button, guard,
    human_size, live_box, machine_mode_text, mode_options, page, who)


def remote_cell(r: projects.Remote) -> str:
    if not r.enabled and not r.active:
        return '<span class="badge muted">off</span>'
    if r.looping:
        return ('<span class="badge danger" title="Ends right after every start; '
                'systemd keeps restarting it">restart loop</span>')
    if not r.active:
        return '<span class="badge danger">stopped</span>'
    if not r.state and r.started and time.time() - r.started > 60:
        return ('<span class="badge warn" title="Remote Control is running, but Claude\'s '
                'terminal shows no status line; Restart brings it back">no status</span>')
    css = {"Ready": "ok", "Connected": "ok"}.get(r.state, "warn")
    return f'<span class="badge {css}">{esc(r.state or "starting")}</span>'


def sessions_cell(p: projects.Project, operate: bool = False) -> str:
    r = p.remote
    live = ""
    if r.used:
        titles = "<br>".join(esc(t) for t in r.sessions)
        live = f'<b>{r.used} running</b><div class="small">{titles}</div>'
    if r.resumed:
        titles = "<br>".join(esc(t) for t in r.resumed)
        live += (f'<b title="Came back with their history after a restart">{len(r.resumed)} resumed</b>'
                 f'<div class="small">{titles}</div>')
    if r.unconnected:
        titles = "<br>".join(esc(t) for t in r.unconnected)
        live += (f'<span class="badge danger" title="Running on this machine, but the app cannot reach it">'
                 f'{len(r.unconnected)} not connected</span><div class="small">{titles}</div>')
    total = (f'<a href="/project/{esc(p.name)}/sessions">{p.history} in total</a>' if operate
             else f"{p.history} in total")
    past = (f'<div class="small muted">{total} · last {ago(p.last_session)}</div>'
            if p.history else '<div class="small muted">none yet</div>')
    return live + past


def git_cell(g: projects.Git) -> str:
    if not g.asked:
        return '<span class="muted">not trusted yet</span>'
    if not g.repo:
        return '<span class="badge muted">no git</span>'
    bits = [f'<span class="mono">{esc(g.branch)}</span>']
    if g.changes:
        bits.append(f'<span class="badge warn">{g.changes} changed</span>')
    if not g.upstream:
        bits.append('<span class="badge warn">no upstream</span>')
    else:
        if g.ahead:
            bits.append(f'<span class="badge warn">{g.ahead} to push</span>')
        if g.behind:
            bits.append(f'<span class="badge">{g.behind} to pull</span>')
        if not (g.changes or g.ahead or g.behind):
            bits.append('<span class="badge ok">clean</span>')
    last = ""
    if g.last_hash:
        last = (f'<div class="small muted gitlast" title="{esc(g.last_subject)}">'
                f'{esc(g.last_hash)} · {ago(g.last_date)} · {esc(g.last_subject)}</div>')
    return " ".join(bits) + last


def mode_cell(p: projects.Project, operate: bool) -> str:
    m = p.mode
    repo = ('<div class="small muted">set by the repo</div>' if m.source == "repo" else "")
    if not operate:
        return esc(projects.MODES.get(m.mode, m.mode)) + repo
    return (f'<form method="post" action="/project/{esc(p.name)}/mode" class="inline">'
            f'<select name="mode" aria-label="Mode of new sessions in {esc(p.name)}" '
            f'onchange="this.form.requestSubmit()">{mode_options(m.mode)}</select></form>{repo}')


def size_cell(p: projects.Project) -> str:
    venv = f'<div class="small muted">.venv {human_size(p.venv_size)}</div>' if p.venv_size else ""
    return human_size(p.size) + venv


def _meter(used: float, total: float, full_is_bad: bool = True) -> str:
    """A bar for how full something is - if that is bad, warn from 80 % and danger from 92 %."""
    pct = 100 * used / total if total else 0
    level = ("danger" if pct >= 92 else "warn" if pct >= 80 else "ok") if full_is_bad else "accent"
    return f'<div class="meter {level}" role="presentation"><i style="--v:{pct:.0f}%"></i></div>'


def login_tile() -> str:
    """Claude's login on this machine: who, and until when."""
    s = projects.auth_status()
    if projects.logged_out():
        return ('<div class="kpi bad"><span class="kpi-label">Claude</span><b>not signed in</b>'
                '<span class="small">nothing new can start</span></div>')
    if not s.get("loggedIn"):
        return ('<div class="kpi"><span class="kpi-label">Claude</span><b>–</b>'
                '<span class="small muted">no answer from claude auth status</span></div>')
    days = projects.expires_in_days()
    when = projects.login_expires()
    soon = days is not None and days <= projects.EXPIRY_WARN_DAYS
    until = (f'until {when.astimezone():%-d %b} · {max(days, 0):.0f} d' if when and days is not None else "")
    plan = esc(s.get("subscriptionType") or s.get("authMethod") or "")
    return (f'<div class="kpi{" warnish" if soon else ""}"><span class="kpi-label">Claude</span>'
            f'<b>signed in</b><span class="small muted">{plan}{" · " if plan and until else ""}{until}</span></div>')


def system_card(s: projects.System, n_projects: int, n_running: int) -> str:
    mem_used, disk_used = s.mem_total - s.mem_available, s.disk_total - s.disk_free
    cores = os.cpu_count() or 1
    return (f'<div class="kpis">'
            f'<div class="kpi"><span class="kpi-label">Memory</span>'
            f'<b>{human_size(s.mem_available)} <span class="kpi-unit">free</span></b>'
            f'{_meter(mem_used, s.mem_total)}<span class="small muted">of {human_size(s.mem_total)}</span></div>'
            f'<div class="kpi"><span class="kpi-label">Disk</span>'
            f'<b>{human_size(s.disk_free)} <span class="kpi-unit">free</span></b>'
            f'{_meter(disk_used, s.disk_total)}<span class="small muted">of {human_size(s.disk_total)}</span></div>'
            f'<div class="kpi"><span class="kpi-label">Load · 1 min</span><b>{s.load:.2f}</b>'
            f'{_meter(min(s.load, cores), cores)}<span class="small muted">{cores} cores</span></div>'
            f'<div class="kpi"><span class="kpi-label">Remote Control</span>'
            f'<b>{n_running}<span class="kpi-unit"> / {n_projects}</span></b>'
            f'{_meter(n_running, n_projects, False)}<span class="small muted">projects running</span></div>'
            f'{login_tile()}</div>')


# --- projects -----------------------------------------------------------------

def _button(name: str, action: str, label: str, confirm: str = "", css: str = "btn-ghost btn-sm") -> str:
    js = f' data-confirm="{esc(confirm)}"' if confirm else ""
    return (f'<form method="post" action="/project/{esc(name)}/rc" class="inline"{js}>'
            f'<input type="hidden" name="action" value="{action}">'
            f'<button class="{css}">{label}</button></form>')

MODE_TEXT = ("Mode is the permission mode new sessions start in, also those that come back "
             "after a restart - a running session keeps its own, switch it in the app. "
             "Auto: a classifier lets safe steps through and asks before risky ones. Accept "
             "edits: file edits in the project go through, commands ask. Ask: asks before "
             "every edit and command. Plan: only plans until you approve.")


def actions_cell(p: projects.Project, pending: bool) -> str:
    r = p.remote
    delete = f'<a class="btn-ghost btn-sm" href="/project/{esc(p.name)}/delete">Delete</a>'
    if not r.trusted:
        trust = f'<a class="btn-ghost btn-sm" href="/project/{esc(p.name)}/trust">Trust…</a>'
        return f'<div class="rowbtns">{trust}{delete}</div>'
    if r.looping:
        # Start does nothing here (it is enabled, systemd restarts it anyway); Stop ends the loop
        n = len(r.resumed)
        stop = _button(p.name, "off", "Stop", (f"{n} resumed session(s) of {p.name} will end. " if n else "")
                       + f"Stop Remote Control for {p.name}? It stays off, also after a reboot.")
        return f'<div class="rowbtns">{stop}</div>'
    if not r.active:
        return f'<div class="rowbtns">{_button(p.name, "on", "Start")}{delete}</div>'
    n = r.used + len(r.resumed)
    back = (f"{r.used} running session(s) of {p.name} come back in the app with their history "
            "- one at work is interrupted. " if r.used else "")
    restart = _button(p.name, "restart", "Restart" + (" ●" if pending else ""),
                      back + f"Restart Remote Control for {p.name}?" if r.used else "",
                      "btn-sm" if pending else "btn-ghost btn-sm")
    stop = _button(p.name, "off", "Stop", (f"{n} running session(s) of {p.name} will end and go to the archive. " if n else "")
                   + f"Stop Remote Control for {p.name}? It stays off, also after a reboot.")
    return f'<div class="rowbtns">{restart}{stop}{delete}</div>'

_ALERT_ICON = ('<svg viewBox="0 0 24 24" aria-hidden="true"><g fill="none" stroke="currentColor" '
               'stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.5 2.5 20h19z"/>'
               '<path d="M12 10v4.5M12 17.2v.1"/></g></svg>')


def reconnect_button(back_to: str, label: str = "Reconnect", css: str = "btn-sm") -> str:
    """Admin → Reconnect (projects.reconnect), also offered right in a warning."""
    return (f'<form method="post" action="/admin/reconnect" class="inline" data-confirm="'
            f'{esc(RECONNECT_TEXT)}"><input type="hidden" name="back" value="{esc(back_to)}">'
            f'<button class="{css}">{esc(label)}</button></form>')

RECONNECT_TEXT = ("Reconnect everything that lost the app? A Remote Control that is down, loops or "
                  "has a session the app cannot reach restarts - its sessions come back with their "
                  "history as new sessions in the app, a step at work is interrupted. A resumed "
                  "session the app cannot reach is resumed anew.")


def _alert(text: str, action: str = "", level: str = "danger") -> str:
    return (f'<div class="alert {level}" role="alert">{_ALERT_ICON}<div class="alert-text">{text}</div>'
            + (f'<div class="alert-act">{action}</div>' if action else "") + '</div>')


def health_notice(ps: list[projects.Project], logged_out: bool, owner: bool = False,
                  expires_in: float | None = None, first_start: bool = False) -> str:
    """What systemd does not report: no login, units that restart without end, sessions
    and servers that lost the app, a login about to run out. The owner gets the fix
    (Admin) right in the warning."""
    notes = []
    sign_in = '<a class="btn btn-sm" href="/admin">Sign in…</a>' if owner else ""
    fix = "" if logged_out or first_start or not owner else reconnect_button("/")
    if logged_out:
        notes.append(_alert('<b>Claude is not signed in on this machine.</b> Running Remote Controls keep going, '
                            'but none can start: do not restart any until you have signed in again '
                            '(Admin, or <code>claude auth login</code> on this machine).', sign_in))
    elif first_start:
        notes.append(_alert("<b>Claude still has its first questions on this machine.</b> Until they are answered "
                            "no session comes back after a restart.",
                            '<a class="btn btn-sm" href="/admin">Answer…</a>' if owner else ""))
    elif expires_in is not None and expires_in <= projects.EXPIRY_WARN_DAYS:
        notes.append(_alert(f"<b>Claude's login on this machine runs out in {max(expires_in, 0):.0f} day(s).</b> "
                            "Sign in again before, or every session loses the app.", sign_in, "warn"))
    looping = [esc(p.name) for p in ps if p.remote.looping]
    if looping:
        notes.append(_alert(f'<b>Remote Control keeps restarting:</b> {", ".join(looping)}. It ends right '
                            'after every start; <code>claude remote-control</code> in the folder shows why.',
                            fix))
    down = [esc(p.name) for p in ps if p.remote.active and p.remote.state in projects.DOWN]
    if down:
        notes.append(_alert(f'<b>Remote Control has lost the app:</b> {", ".join(down)}.', fix))
    lost = [f"{esc(p.name)}: {esc(t)}" for p in ps for t in p.remote.unconnected]
    if lost:
        notes.append(_alert(f'<b>Sessions not connected to the app:</b> {", ".join(lost)}. They run on this machine '
                            'but cannot answer you; Reconnect starts them again with their history.', fix))
    if cloud.deaf() and not logged_out:
        notes.append(_alert('<b>No word from the app about your sessions.</b> This machine is offline, or an '
                            'update of Claude Code changed how to ask. Everything else keeps working; what you '
                            'archive, delete or rename in the app does not show here for now, and sessions '
                            'that ended wait before they come back.', "", "warn"))
    return f'<div class="alerts">{"".join(notes)}</div>' if notes else ""


def _status(r: projects.Remote) -> str:
    """The card's colour: ok, warn, danger or off."""
    if not r.enabled and not r.active:
        return "off"
    if r.looping or not r.active or r.unconnected or r.state in projects.DOWN:
        return "danger"
    return "ok" if r.state in ("Ready", "Connected") else "warn"


def _tags(p: projects.Project) -> str:
    """What the filter chips pick by (RC.filter)."""
    r, g = p.remote, p.git
    tags = (("running", r.active), ("sessions", bool(r.used or r.resumed)),
            ("attention", _status(r) in ("danger", "warn")),
            ("changes", bool(g.changes or g.ahead or (g.repo and g.asked and not g.upstream))))
    return " ".join(t for t, on in tags if on)


def project_card(p: projects.Project, operate: bool, pending: bool) -> str:
    st = _status(p.remote)
    return (f'<article class="pcard {st}" data-name="{esc(p.name.lower())}" data-tags="{_tags(p)}">'
            f'<div class="pcard-head" data-fold-head><span class="dot {st}" aria-hidden="true"></span>'
            f'<div class="pcard-name">{project_title(p, operate)}</div>{remote_cell(p.remote)}'
            f'{fold_button(p.name)}</div>'
            f'<div class="pcard-body">'
            f'<div class="pf"><span class="pf-label">Sessions</span><div>{sessions_cell(p, operate)}</div></div>'
            f'<div class="pf"><span class="pf-label">Git</span><div>{git_cell(p.git)}</div></div>'
            f'<div class="pf-row"><div class="pf mode"><span class="pf-label">Mode</span>{mode_cell(p, operate)}</div>'
            f'<div class="pf"><span class="pf-label">Size</span><div>{size_cell(p)}</div></div></div></div>'
            + (f'<div class="pcard-foot">{actions_cell(p, pending)}</div>' if operate else "")
            + '</article>')

FILTER_BAR = """<div class="filterbar" id="pfilter" role="search">
<label class="fsearch">{icon}<input type="search" placeholder="Filter projects" aria-label="Filter projects"
 autocomplete="off" spellcheck="false"><kbd>/</kbd></label>
<div class="chips" role="group" aria-label="Show only">
<button type="button" class="chip" data-tag="running">Running</button>
<button type="button" class="chip" data-tag="sessions">With sessions</button>
<button type="button" class="chip" data-tag="attention">Needs attention</button>
<button type="button" class="chip" data-tag="changes">Unsaved work</button></div>{fold}</div>"""


def overview(request: Request) -> HTMLResponse:
    login, role = who(request)
    if role is None:
        return denied(login)
    ps = projects.all_projects()
    operate = auth.can_operate(role)
    changed = plugins.restart_since() if operate else 0
    cards = (f'<div class="pgrid" data-fold="projects">{"".join(project_card(p, operate, plugins.needs_restart(p.remote, changed)) for p in ps)}'
             '</div><div class="empty" id="pfilter-none" hidden>No project matches the filter.</div>'
             if ps else f'<div class="empty">No project folders in {esc(projects.root())}.</div>')
    running = sum(1 for p in ps if p.remote.active)
    hint = ('<p class="hint">● = still on old plugins or Claude\'s old time zone:'
            ' restart to load the change.</p>'
            if any(plugins.needs_restart(p.remote, changed) for p in ps) else "")
    tools = ""
    if operate:
        folders, sessions = len(manage.trash()), transcripts.all_in_trash()
        n = folders + sessions  # what Empty trash removes
        tools = (f'<div class="actions"><a class="btn-ghost" href="/trash" title="{folders} project '
                 f'folder(s), {sessions} deleted session(s)">Trash{f" ({n})" if n else ""}</a>'
                 '<a class="btn" href="/new">New project</a></div>')
    attention = sum(1 for p in ps if _status(p.remote) in ("danger", "warn"))
    sub = (f'{len(ps)} projects · {running} with Remote Control'
           + (f' · <span class="attn">{attention} need attention</span>' if attention else " · all well"))
    body = (_projects_selbar() if operate else "") + (
                '<div class="tablehead pagehead"><div><h1>Projects</h1>'
                + live_box(f'<p class="subtitle">{sub}</p>', "live-sub") + f'</div>{tools}</div>'
                + live_box(f'{health_notice(ps, projects.logged_out(), auth.role_of(login) == "owner", projects.expires_in_days(), projects.first_start_open())}'
                           f'{system_card(projects.system(), len(ps), running)}')
                + (FILTER_BAR.format(icon=SEARCH_ICON, fold=FOLD_ALL) if ps else "")
                + live_box(cards + hint, "live-cards")
                + f'<p class="hint">Folders in {esc(projects.root())}. {MODE_TEXT} {machine_mode_text()}</p>'
                + LIVE_SCRIPT + (PROJECTS_JS if operate else "") + FOLD_SCRIPT + "<script>RC.filter()</script>")
    return page("Projects", body, login, flash=flash_of(request), full=True)


def project_title(p: projects.Project, operate: bool) -> str:
    """The name - for an operator with a box to pick the project, if it keeps sessions."""
    if not (operate and p.history):
        return f'<b>{esc(p.name)}</b>'
    return (f'<label class="pickname"><input type="checkbox" class="pick" value="{esc(p.name)}" '
            f'aria-label="Select {esc(p.name)}"><b>{esc(p.name)}</b></label>')


def _projects_selbar() -> str:
    return ('<form id="pj-sel" class="selbar" method="post" action="/sessions/delete" hidden>'
            '<span><span id="pj-count"></span> <span class="small muted">· only ended sessions '
            'are deleted, running ones stay</span></span><div class="rowbtns">'
            '<button class="btn-sm">Delete sessions</button>'
            '<button type="button" class="btn-ghost btn-sm" id="pj-clear">Clear</button></div></form>')


# Picked projects live in a Set outside #live, so a refresh keeps them; the
# form gets one hidden `project` per pick when it is sent.
PROJECTS_JS = """<script>
RC.page(signal => {
  const form = document.getElementById('pj-sel'), count = document.getElementById('pj-count');
  const picked = new Set(), boxes = () => [...document.querySelectorAll('.pgrid input.pick')];
  function sync() {
    const there = new Set(boxes().map(b => b.value));
    picked.forEach(v => there.has(v) || picked.delete(v));
    boxes().forEach(b => { b.checked = picked.has(b.value); b.closest('.pcard').classList.toggle('picked', b.checked); });
    form.hidden = !picked.size;
    count.textContent = picked.size + ' project(s) selected';
    form.querySelectorAll('input[name=project]').forEach(i => i.remove());
    for (const n of picked) {
      const i = document.createElement('input');
      Object.assign(i, {type: 'hidden', name: 'project', value: n});
      form.append(i);
    }
    form.dataset.confirm = `Delete every stored session of ${[...picked].join(', ')}? They move to the trash; `
      + 'running sessions stay.';
  }
  document.addEventListener('change', e => {
    if (!e.target.matches('.pgrid input.pick')) return;
    e.target.checked ? picked.add(e.target.value) : picked.delete(e.target.value);
    sync();
  }, {signal});
  document.getElementById('pj-clear').addEventListener('click', () => { picked.clear(); sync(); });
  document.addEventListener('live-swap', sync, {signal});
  sync();
});
</script>"""


async def remote_control(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    name = request.path_params["name"]
    action = (await request.form()).get("action", "")
    ok, out = await run_in_threadpool(projects.remote_action, name, action)
    verb = {"on": "started", "off": "stopped", "restart": "restarted"}.get(action, action)
    return back("/", f"Remote Control for {name} {verb}. {out}".strip() if ok else f"{name}: {out}")


async def project_mode(request: Request):
    login, bad = guard(request)
    if bad:
        return bad
    mode = str((await request.form()).get("mode", ""))
    ok, msg = await run_in_threadpool(projects.set_mode, request.path_params["name"], mode)
    return back("/", msg)
