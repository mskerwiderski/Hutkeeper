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

> **Not ready yet.** An installation guide and a security review come before 1.0.

Not affiliated with or endorsed by Anthropic. "Claude" is a trademark of
Anthropic. A private project: no promise of support.

## What it needs

Linux with systemd (Debian, Ubuntu, Raspberry Pi OS; amd64 or arm64), Python
3.12, Claude Code with Remote Control, `tmux`, `git`; optional the GitHub CLI
`gh` and `poppler-utils` (PDF preview). No Docker: Hutkeeper steers your
user's systemd, tmux and Claude.

## The way in

Hutkeeper listens on `127.0.0.1:8790` only. Pick one way to reach it and set
the address as `HUTKEEPER_URL` in `~/.config/hutkeeper/config.env`:

- **Tailscale** (recommended: not on the internet at all):
  `tailscale serve --bg --https=443 http://127.0.0.1:8790`
- **A reverse proxy** on the same machine that has a certificate and passes on
  `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`. Caddy does by itself:

  ```
  hut.example.com {
      reverse_proxy 127.0.0.1:8790
  }
  ```

- **An SSH tunnel**, nothing to set up: `ssh -L 8790:127.0.0.1:8790 machine`,
  then <http://localhost:8790>. A passkey made there works only there.

## Accounts

`install.sh` ends with a code: open `/setup`, enter it, and you are the owner.
A new code: `hutkeeper setup-code`.

| Role | may |
|---|---|
| `owner` | everything, also Admin: accounts, Claude's login, Files from outside |
| `operate` | everything except Admin - as much as a shell on the machine |
| `view` | look, change nothing |

- An owner creates an account under Admin and passes on its link (once, 48
  hours). There is no sign-up and no mail.
- You sign in with a **passkey** (as many as you like) or a **password**; with a
  passkey you can switch the password off. Account lists every browser that is
  signed in, each can be signed out. A browser stays in for 30 days after its
  last use.
- Whatever decides who gets in asks for the passkey or password again when the
  last time was more than 10 minutes ago.
- **Locked out?** `hutkeeper reset-access <name>` in the terminal takes away the
  account's passkeys, password and sessions and prints a new link.
  `hutkeeper accounts` lists the names.

Accounts live in `~/.config/hutkeeper/accounts.db`: passwords as scrypt hashes,
passkeys as public keys, tokens only as hashes. Passkeys belong to the host
name: after a new address each account needs a new one (sign in with the
password, or `reset-access`).

## Good to know

- Whoever may operate Hutkeeper can do through Claude what your Linux user can
  do. Only let in people you would give a shell.
- Never bind it to another address than `127.0.0.1`: without HTTPS in front
  anybody on the way can read along.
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
