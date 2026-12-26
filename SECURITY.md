# Security

## Reporting

Please report a weakness privately: on GitHub under **Security → Report a
vulnerability**, not as an issue. This is a private project without a promise
of support; an answer may take a few days. Only the latest version gets fixes.

## What Hutkeeper protects, and what it does not

Hutkeeper steers Claude Code as your Linux user. So the question is who gets in:

- **`owner` and `operate` are as good as a shell** as your Linux user: they
  start projects, and Claude runs commands in them. No role limits what Claude
  itself may do; that is up to its permission mode.
- **`view`** reads the overview (projects, names of running sessions), plugins
  and all shared files, but not what was said in a session. It changes nothing.
- **Whoever has a shell as your Linux user** owns Hutkeeper anyway
  (`hutkeeper reset-access`), and so does root.
- **Other users of the machine** reach the port on `127.0.0.1` as well; they
  meet the same sign-in as everybody.

## How the way in is guarded

- It listens on `127.0.0.1` only. HTTPS comes from what you put in front.
- Without a session nothing answers but the sign-in, the setup page, a one-time
  link and the styles (`hutkeeper/gate.py`; the tests walk every route).
- The first account needs a code from the terminal.
- Passkeys with user verification; passwords as scrypt hashes, attempts
  limited per name and address. No sign-up, no reset by mail.
- The session cookie is `HttpOnly`, `Secure`, `SameSite=Lax`, bound to the host
  (over `http://localhost` without `Secure`). Only its SHA-256 is stored, as
  with one-time links.
- Actions are accepted from Hutkeeper's own pages only. What decides who gets in
  wants a confirmation that is not older than 10 minutes.
- No page can be framed. Files open sandboxed, except PDFs, which browsers
  refuse to show that way.

**Files from outside** is off unless an owner switches it on. It is a process of
its own that has only the pages of the shared files (`hutkeeper/outside_web.py`),
behind the same gate. A browser out there names an account and shows a code, and
that account lets it in from Hutkeeper; no password is typed there. The page
answers the same whether the account exists or not, and limits requests per
address and name. Such a session counts for the shared files only, has the role
of its account, and ends with the browser, after 12 hours at the latest, or as
soon as the account loses the right.

## What you should do

- Keep it off the open internet if you can: Tailscale or an SSH tunnel.
- Give `operate` only to people you would give a shell.
- Do not put secrets into the shared files: every account reads them.
- Keep the machine, Claude Code and Hutkeeper (`git pull && ./install.sh`) up to
  date.
