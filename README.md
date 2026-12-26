<p align="center">
  <img src="docs/hero.webp" alt="Hutkeeper: your Claude Code machine, well looked after. Its projects page in a browser and on a phone.">
</p>

<p align="center">
  <a href="https://github.com/mskerwiderski/Hutkeeper/actions/workflows/ci.yml"><img src="https://github.com/mskerwiderski/Hutkeeper/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-4f8cff" alt="Python 3.12 or newer">
  <img src="https://img.shields.io/badge/linux-amd64%20%C2%B7%20arm64-7b6cff" alt="Linux, amd64 and arm64">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-ffd166" alt="MIT license"></a>
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/guide.md">Guide</a> ·
  <a href="SECURITY.md">Security</a>
</p>

[Claude Code](https://claude.com/claude-code) runs on a Linux machine of yours, and you
talk to it from the Claude app, on the sofa or on the train. **Hutkeeper is the web page for
everything around it**: it keeps the sessions running, brings them back after a
reboot, and hands files back and forth.

<table>
<tr>
<td width="33%" valign="top"><img src="docs/icons/remote.svg" width="30" alt=""><br><b>Remote Control</b><br>Start, stop and restart it per project. After an outage or a reboot exactly your active sessions come back.</td>
<td width="33%" valign="top"><img src="docs/icons/sessions.svg" width="30" alt=""><br><b>Sessions</b><br>Active, archived and deleted, just as in the Claude app, each with its history.</td>
<td width="33%" valign="top"><img src="docs/icons/projects.svg" width="30" alt=""><br><b>Projects</b><br>New, clone, trust, delete into a trash. The git state of all of them at a glance.</td>
</tr>
<tr>
<td width="33%" valign="top"><img src="docs/icons/files.svg" width="30" alt=""><br><b>Shared files</b><br>One folder per project: what Claude makes for you, and what you give Claude.</td>
<td width="33%" valign="top"><img src="docs/icons/watch.svg" width="30" alt=""><br><b>Early warnings</b><br>Claude's login, memory, disk, stuck sessions: you hear of it before something breaks.</td>
<td width="33%" valign="top"><img src="docs/icons/accounts.svg" width="30" alt=""><br><b>Accounts</b><br>Passkeys, three roles, one-time links. For you and whoever you let in.</td>
</tr>
</table>

And plugins, the permission mode per project, Claude's time zone, and a `hutkeeper doctor`
that says what is wrong and how to fix it.

## A look inside

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/projects-dark.webp">
  <img src="docs/projects-light.webp" width="100%" alt="The projects of a machine, five of them with Remote Control">
</picture>

<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/files-dark.webp">
    <img src="docs/files-light.webp" width="72%" alt="The shared files of a project">
  </picture>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/phone-dark.webp">
    <img src="docs/phone-light.webp" width="26%" alt="The projects on a phone">
  </picture>
</p>

## How it works

```mermaid
flowchart LR
    app["Claude app<br>phone, web, desktop"] <-->|your sessions| rc
    browser["Any browser"] -->|"HTTPS: Tailscale,<br>Caddy or SSH"| hut
    subgraph machine["Your Linux machine"]
        hut["<b>Hutkeeper</b>"] -->|starts, watches,<br>brings back| rc["Remote Control<br>one per project"]
        rc --> projects["~/Projects"]
        hut <--> files["~/Files"]
        rc <--> files
    end
    style hut fill:#4f8cff,stroke:#7b6cff,color:#ffffff
    style machine fill:#4f8cff14,stroke:#4f8cff
```

- **No Docker, no root, no database server.** It runs as your user and steers what is
  already there: systemd, tmux, git and Claude Code.
- **Not on the internet by itself.** It listens on `127.0.0.1` only; you choose the way in.
- **Nothing is gone by accident.** Projects, files and sessions go to a trash first.

> [!WARNING]
> Whoever may operate Hutkeeper can do through Claude what your Linux user can do. Only
> let in people you would give a shell. More: [SECURITY.md](SECURITY.md).

> [!NOTE]
> **Not 1.0 yet**: some weeks of daily use come first. Hutkeeper reads Claude Code's
> terminal and uses functions of it that are not documented, so an update of Claude Code
> can break parts of it.

## Install

You need Linux with systemd and Python 3.12 or newer (Debian 13, Ubuntu 24.04,
a current Raspberry Pi OS), amd64 or arm64, and a claude.ai subscription:
[Remote Control](https://code.claude.com/docs/en/remote-control) does not work
with an API key. No Docker: Hutkeeper steers your user's systemd, tmux and Claude.

**1. The machine.** As the user Claude works as; `gh` (GitHub repositories) and
`poppler-utils` (PDF previews) are optional:

```bash
sudo apt install python3-venv tmux git gh poppler-utils
sudo loginctl enable-linger $USER     # keeps it running when you are logged out
```

**2. Claude Code**, [installed](https://code.claude.com/docs/en/setup) and signed in.
Start it once and answer its first questions (colours, sign-in, security notes); when it
asks whether to trust the folder, you can leave. `claude auth login` alone does not ask
them, and a session would later wait there instead of going on:

```bash
curl -fsSL https://claude.ai/install.sh | bash
claude
```

**3. The way in.** Hutkeeper listens on `127.0.0.1:8790` only. Pick one:

- **Tailscale** (recommended: not on the internet at all). The command prints
  the address:

  ```bash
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

```bash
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

```bash
git pull && ./install.sh     # running sessions go on
./uninstall.sh               # projects, files, settings and accounts stay
```

## Read on

| | |
|---|---|
| [Guide](docs/guide.md) | accounts and roles, files from outside, commands, where things are |
| [Security](SECURITY.md) | what Hutkeeper protects and what it does not, reporting a weakness |
| [Settings](config.env.example) | every setting, explained |

## Develop

```bash
uv sync --extra dev
.venv/bin/python -m pytest -q
```

`hutkeeper/pages/` holds the pages, one module per tab; the modules beside it
do the work and know nothing of HTML. No framework, no build step: every page
works without JavaScript, `static/app.js` only makes it smoother. CI also goes
the whole way of this README on a fresh machine (`tests/install-test.sh`).

---

<p align="center">
  <img src="hutkeeper/static/favicon.svg" width="28" alt=""><br>
  <sub><a href="LICENSE">MIT</a> · A private project, no promise of support.<br>
  Not affiliated with or endorsed by Anthropic. "Claude" is a trademark of Anthropic.</sub>
</p>
