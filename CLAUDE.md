# Hutkeeper

Web page that looks after a Linux machine running Claude Code. What it does:
`README.md`. Docs, comments and UI are English.

- **This repo is public.** Nothing host-specific or personal: no real host
  names, addresses, logins or names of people, also not in tests and commits.
- **Keep it simple.** Starlette, HTML from f-strings, no build step. State lives
  in git, systemd, tmux and the file system; only accounts and their sessions
  are in a small SQLite file (`auth.py`).
- **Who a request is comes from the session cookie, through `gate.py`** - never
  from a header. A new page is closed by default; a new POST route needs
  `guard` or `owner_action`, and `fresh=True` (or `confirmed`) when it decides
  who gets in. `tests/test_auth.py` walks all routes.
- **`outside_web.py` is on the internet**: a process of its own with the same
  gate, other sessions and only the Files pages. Nothing else goes in there, and
  it tells nobody which accounts exist. `tests/test_outside.py` walks its routes.
- **Files of a project are somebody else's.** Never follow a link in one, never
  write to a name it could have prepared, run git only in a trusted folder
  (`projects.git_state`), and expect names and output that are no UTF-8.
- **No request waits while it holds a thread** (`run_in_threadpool` has 40 for
  all pages): refuse, or wait with a limiter of its own (`pages/files._PdfPage`).
- **Never delete for good.** Projects, files and sessions move to a `.trash`.
- **Never end Remote Control hard** (`kill`, `tmux kill-server`), only through
  systemd - otherwise a dead environment stays in the Claude app.
- Every project name goes through `projects.valid_name`; no paths from a
  request, no free command line.
- **The app listens on `127.0.0.1` only.**
- **Pages load without a reload** (`static/app.js`), and every page must work
  without JavaScript. A page's own script goes in `RC.page(signal => …)` and
  passes `{signal}` to its listeners (timers: `RC.every`), otherwise it runs
  twice after a soft page change. Questions via `data-confirm`, not
  `confirm()`; a box that updates itself is `live_box(…)` with its own id.
- `static/ui/` is a copy of a design system: never edit it here, app styles go
  in `static/app.css`.
- What `install.sh` or a unit needs is checked in `doctor.py`, too, and
  `tests/install-test.sh` goes the whole way of the README in CI.
- Claude Code internals (`cloud.py`, terminal texts in `projects.py`) can change
  with any update: an unclear answer must never lead to a decision.
