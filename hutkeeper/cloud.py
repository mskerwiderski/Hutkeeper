"""What the Claude service says of the account's sessions in the app.

Asked through Claude Code itself: control requests on the stdin of
`claude -p --input-format stream-json`, which answers with its own sign-in -
Hutkeeper never touches the token. No prompt is sent, so it costs nothing.
Claude refuses these requests to a program started inside a Claude session
(`started_by_session`); Hutkeeper runs as a service, outside.

`get_cloud_session` is marked internal in the CLI and may change with an
update. Whatever is not clearly answered stays unknown (left out), and
unknown never leads to a decision (projects.sync_sessions).
"""

import json
import subprocess
import threading
import time
from pathlib import Path

DEAF_AFTER = 900  # seconds without one clear answer before the pages say so
_deaf_since = 0.0  # when the clear answers stopped; 0 = they come
TIMEOUT = 90  # seconds for one whole conversation with Claude (a Pi starts it slowly)
# no project or user settings: none of their hooks run, no plugins load; the sign-in
# stays (--bare would drop it); and nothing is kept as a session of its own
CMD = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json",
       "--verbose", "--setting-sources", "local", "--no-session-persistence"]


def _home() -> Path:
    d = Path.home() / ".local/state/hutkeeper/cloud"  # an empty folder: no project there
    d.mkdir(parents=True, exist_ok=True)
    return d


def ask(requests: list[dict]) -> list[dict] | None:
    """The answers to these control requests, in order, one after the other (Claude
    serves only a few at once); None if Claude could not be asked at all."""
    try:
        p = subprocess.Popen(CMD, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, cwd=_home())
    except OSError:
        return None
    timer = threading.Timer(TIMEOUT, p.kill)  # a plain `claude -p`, no Remote Control
    timer.start()
    answers: list[dict] = []
    try:
        for n, req in enumerate([{"subtype": "initialize"}, *requests]):
            p.stdin.write(json.dumps({"type": "control_request", "request_id": f"r{n}",
                                      "request": req}) + "\n")
            p.stdin.flush()
            answer = _answer(p, f"r{n}")
            if answer is None:
                return None
            if n:
                answers.append(answer)
        return answers
    except (OSError, ValueError):
        return None
    finally:
        timer.cancel()
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def _answer(p: subprocess.Popen, rid: str) -> dict | None:
    for line in p.stdout:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        r = d.get("response") if d.get("type") == "control_response" else None
        if isinstance(r, dict) and r.get("request_id") == rid:
            body = r.get("response")
            return body if r.get("subtype") == "success" and isinstance(body, dict) else {}
    return None  # Claude ended without answering


def state(answer: dict) -> str:
    """One answer of get_cloud_session: "active", "archived", "gone" (deleted in the
    app) or "" when it says nothing clear."""
    if answer.get("status") == "unavailable":
        return "gone" if answer.get("reason") == "not_found" else ""
    if answer.get("status") != "ok":
        return ""
    s = answer.get("session") if isinstance(answer.get("session"), dict) else answer
    words = {s.get("status"), s.get("lifecycle_status")}
    if "archived" in words:
        return "archived"
    return "active" if words & {"running", "idle", "requires_action", "pending", "active"} else ""


def title(answer: dict) -> str:
    """The session's title in the app, one line ("" if none) - shown as text only."""
    s = answer.get("session") if isinstance(answer.get("session"), dict) else answer
    t = s.get("title") if isinstance(s, dict) else None
    return " ".join(t.split())[:200] if isinstance(t, str) else ""


def look(app_ids: list[str]) -> dict[str, tuple[str, str]]:
    """State (see state()) and title in the app of these sessions (ids session_...);
    those Claude gave no answer for are left out."""
    ids = list(dict.fromkeys(app_ids))
    if not ids:
        return {}
    answers = ask([{"subtype": "get_cloud_session", "session_id": i} for i in ids]) or []
    out = {i: (state(a), title(a)) for i, a in zip(ids, answers) if a}
    global _deaf_since
    _deaf_since = 0.0 if any(st for st, _ in out.values()) else _deaf_since or time.time()
    return out


def deaf() -> bool:
    """For a while now Claude has not said anything clear about any session: offline, or
    an update of Claude Code changed the question. The rest goes on; only what happens
    to a session in the app (archived, deleted, its title) does not arrive here."""
    return bool(_deaf_since) and time.time() - _deaf_since > DEAF_AFTER
