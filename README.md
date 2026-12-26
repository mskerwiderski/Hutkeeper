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
- **Accounts** of its own, with passkeys, for you and whoever you let in.

![The projects of a machine, three of them with Remote Control](docs/projects.png)

<img src="docs/phone.png" width="280" alt="The same on a phone"> <img src="docs/files.png" width="560" alt="The shared files of a project">

> **Not ready yet.** A security review and some weeks of daily use come before 1.0.

Not affiliated with or endorsed by Anthropic. "Claude" is a trademark of
Anthropic. A private project: no promise of support.

## Before you start

- Whoever may operate Hutkeeper can do through Claude what your Linux user can
  do. Only let in people you would give a shell. More: [SECURITY.md](SECURITY.md).
- It reads Claude Code's terminal and uses functions of it that are not
  documented. An update of Claude Code can break parts of it.

## Install

You need Linux with systemd and Python 3.12 or newer (Debian 13, Ubuntu 24.04,
a current Raspberry Pi OS), amd64 or arm64, and a claude.ai subscription:
[Remote Control](https://code.claude.com/docs/en/remote-control) does not work
with an API key. No Docker: Hutkeeper steers your user's systemd, tmux and Claude.

**1. The machine.** As the user Claude works as; `gh` (GitHub repositories) and
`poppler-utils` (PDF previews) are optional:

```
sudo apt install python3-venv tmux git gh poppler-utils
sudo loginctl enable-linger $USER     # keeps it running when you are logged out
```

**2. Claude Code**, [installed](https://code.claude.com/docs/en/setup) and signed in.
Start it once and answer its first questions (colours, sign-in, security notes); when it
asks whether to trust the folder, you can leave. `claude auth login` alone does not ask
them, and a session would later wait there instead of going on:

```
curl -fsSL https://claude.ai/install.sh | bash
claude
```

**3. The way in.** Hutkeeper listens on `127.0.0.1:8790` only. Pick one:

- **Tailscale** (recommended: not on the internet at all). The command prints
  the address:

  ```
  sudo tailscale serve --bg --https=443 http://127.0.0.1:8790
  ```

- **A reverse proxy** on the same machine that has a certificate and passes on
  `Host`, `X-Forwarded-For` and `X-Forwarded-Proto`. Caddy does by itself:

  ```
  hut.example.com {
      reverse_proxy 127.0.0.1:8790
  }
  ```

- **An SSH tunnel**, nothing to set up: `ssh -L 8790:127.0.0.1:8790 machine`,
  then <http://localhost:8790>. Leave out `--url` below.

**4. Hutkeeper**, with the address of step 3:

```
git clone https://github.com/mskerwiderski/Hutkeeper.git
cd Hutkeeper
./install.sh --url https://hut.example.com
```

It installs a copy into `~/.local/lib/hutkeeper`, without sudo, and starts it.
Then it checks everything above and says what is missing and how to fix it
(again any time: `hutkeeper doctor`), and prints a **setup code**.

With `--claude-md` it also tells Claude about the shared folder
(`~/.claude/CLAUDE.md`), so that Claude puts files there and sends you the link.

**5. Your account.** Open the address, enter the code, choose a passkey or a
password. **New project** then takes you through the first one; once its Remote
Control runs, it is in the Claude app.

### Update and remove

```
git pull && ./install.sh     # running sessions go on
./uninstall.sh               # projects, files, settings and accounts stay
```

## Accounts

| Role | may |
|---|---|
| `owner` | everything, also Admin: accounts, Claude's login, Files from outside |
| `operate` | everything except Admin - as much as a shell on the machine |
| `view` | look at projects, plugins and shared files, change nothing |

- An owner creates an account under Admin and passes on its link (once, 48
  hours). There is no sign-up and no mail.
- You sign in with a **passkey** (as many as you like) or a **password**; with a
  passkey you can switch the password off. Account lists every browser that is
  signed in, each can be signed out. A browser stays in for 30 days after its
  last use.
- Whatever decides who gets in asks for the passkey or password again when the
  last time was more than 10 minutes ago.
- Passkeys belong to the host name: after a new address each account needs a new
  one (sign in with the password, or `reset-access`).

### Files from outside

For a computer that cannot reach Hutkeeper, an owner can put the shared files -
and nothing else - on the internet, at an address of its own. Two ways; either way, tick
under Admin the accounts that may sign in from outside.

**With a domain and a reverse proxy**, no Tailscale needed:

1. A second name that leads to the machine, and the proxy to port 8791 - not to 8790,
   that is all of Hutkeeper. In Caddy:

   ```
   files.example.com {
       reverse_proxy 127.0.0.1:8791
   }
   ```
2. In `~/.config/hutkeeper/config.env`: `HUTKEEPER_OUTSIDE_URL=https://files.example.com`,
   then `systemctl --user restart hutkeeper`.
3. In Hutkeeper: Admin → Files from outside → **Switch on**. `hutkeeper doctor` checks
   that the address leads to the right place.

**With Tailscale** on the machine (installed; the way in may be another), through a second,
separate node with [Funnel](https://tailscale.com/kb/1223/funnel), without root:

1. In the Tailscale admin console switch on MagicDNS and HTTPS certificates
   (DNS), and add to the policy file (Access controls):

   ```
   "tagOwners": {"tag:funnel": ["autogroup:admin"]},
   "nodeAttrs": [{"target": ["tag:funnel"], "attr": ["funnel"]}],
   ```
2. Generate an auth key there (Settings → Keys): not reusable, tag `tag:funnel`.
3. In Hutkeeper: Admin → Files from outside → **Switch on**, then paste the key.

A browser out there shows a code. Type it in Hutkeeper under Account → Files from
outside, and that browser is in as you. No password is typed out there, and the
session ends with the browser, after 12 hours at the latest.

### In the terminal of the machine

| Command | does |
|---|---|
| `hutkeeper doctor` | checks what Hutkeeper needs and whether the address works |
| `hutkeeper setup-code` | a new code, while nobody has an account yet |
| `hutkeeper accounts` | who has an account |
| `hutkeeper reset-access <name>` | **locked out?** Takes away the account's passkeys, password and sessions, prints a new link |

## Where things are

| | |
|---|---|
| `~/Projects`, `~/Files` | projects and shared files (`HUTKEEPER_ROOT`, `HUTKEEPER_FILES`) |
| `~/.config/hutkeeper/config.env` | settings, each explained; then `systemctl --user restart hutkeeper` |
| `~/.config/hutkeeper/accounts.db` | accounts: passwords and tokens only as hashes |
| `~/.local/state/hutkeeper/status.json` | what needs attention, for a monitoring of your own |
| `journalctl --user -u hutkeeper` | its log |

Deleted projects, files and sessions go to a trash; only "Empty trash" is for
good.

## Develop

```
uv sync --extra dev
.venv/bin/python -m pytest -q
```

`hutkeeper/pages/` holds the pages, one module per tab; the modules beside it
do the work and know nothing of HTML. No framework, no build step: every page
works without JavaScript, `static/app.js` only makes it smoother. CI also goes
the whole way of this README on a fresh machine (`tests/install-test.sh`).

## License

[MIT](LICENSE)
