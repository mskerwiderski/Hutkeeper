<img src="hutkeeper/static/favicon.svg" width="72" alt="">

# Hutkeeper

Looks after a Linux machine that runs [Claude Code](https://claude.com/claude-code)
for you. You keep working in the Claude app; Hutkeeper is the web page for
everything around it:

- **Remote Control** per project: start, stop, restart - and after an outage or
  a reboot exactly your active sessions come back.
- **Sessions**: active, archived and deleted as in the app, with their history.
- **Projects**: new, clone, trust, delete into a trash; git state at a glance.
- **Files**: one shared folder per project, for what Claude makes for you and
  what you give Claude.
- **Plugins**, Claude's login, time zone, and warnings before something breaks.

> **Not ready yet.** Sign-in still relies on Tailscale. Accounts of its own with
> passkeys, an installation guide and a security review come before 1.0.

Not affiliated with or endorsed by Anthropic. "Claude" is a trademark of
Anthropic. A private project: no promise of support.

## What it needs

Linux with systemd (Debian, Ubuntu, Raspberry Pi OS; amd64 or arm64), Python
3.12, Claude Code with Remote Control, `tmux`, `git`; optional the GitHub CLI
`gh` and `poppler-utils` (PDF preview). No Docker: Hutkeeper steers your
user's systemd, tmux and Claude.

## Good to know

- Whoever may operate Hutkeeper can do through Claude what your Linux user can
  do. Only let in people you would give a shell.
- It listens on `127.0.0.1` only; HTTPS goes in front. Never bind it to another
  address.
- It reads Claude Code's terminal and uses functions of it that are not
  documented. An update of Claude Code can break parts of it.
- Nothing is deleted for good except by "Empty trash".

## Develop

```
uv venv .venv && uv pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

`hutkeeper/pages/` holds the pages, one module per tab; the modules beside it
do the work and know nothing of HTML. No framework, no build step: every page
works without JavaScript, `static/app.js` only makes it smoother.

## License

[MIT](LICENSE)
