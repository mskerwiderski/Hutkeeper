# Guide

What comes after [installing](../README.md#install).

[Accounts](#accounts) · [Files from outside](#files-from-outside) ·
[In the terminal](#in-the-terminal-of-the-machine) · [Where things are](#where-things-are)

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

## Files from outside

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

## In the terminal of the machine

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
