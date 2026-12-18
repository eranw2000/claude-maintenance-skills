"""Tell a person's own sessions apart from headless `claude -p` runs, for SessionStart hooks.

Why not the environment: CLAUDE_JOB_DIR and CLAUDE_CODE_SESSION_ATTENDED=0 are set in every
background session, and the agent view starts every session in the background, so a hook that
skips on them skips every session a person opens. A headless child also inherits both from its
parent.
Measured with a probe hook in a real `claude -p` run started from a
background session: CLAUDE_JOB_DIR set, ATTENDED "0", and its session file already present at
SessionStart with `"entrypoint": "sdk-cli"`, `"kind": "interactive"`. The background session
that started it has `"entrypoint": "cli"`, `"kind": "bg"`.

So the session file decides: ~/.claude/sessions/<pid>.json, matched by `sessionId`.
- entrypoint starting with "sdk" (`claude -p`, the Agent SDK): headless, skip.
- any other entrypoint: a person's session, run.
- no file for this session (yet): wait up to WAIT_SECONDS, then "unknown". Each caller picks
  what unknown means for it.
  clean-sessions-start.py skips and LOGS it, so a hook that stops running leaves a
  trace instead of silence.
"""
import glob
import json
import os
import time

SESSIONS_DIR = os.path.join(os.path.expanduser("~"), ".claude", "sessions")
WAIT_SECONDS = 5.0


def find_session(session_id, sessions_dir=SESSIONS_DIR):
    if not session_id:
        return None
    for path in glob.glob(os.path.join(sessions_dir, "*.json")):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("sessionId") == session_id:
            return data
    return None


def session_kind(session_id, sessions_dir=SESSIONS_DIR, wait=WAIT_SECONDS, sleep=time.sleep):
    """("person" | "headless" | "unknown", a plain reason for the log)."""
    deadline_steps = max(int(wait / 0.5), 0)
    data = find_session(session_id, sessions_dir)
    for _ in range(deadline_steps):
        if data is not None:
            break
        sleep(0.5)
        data = find_session(session_id, sessions_dir)
    if data is None:
        return "unknown", "no session file for %s in %s" % (session_id, sessions_dir)
    entry = str(data.get("entrypoint") or "")
    if entry.startswith("sdk"):
        return "headless", "a headless run (entrypoint %s)" % entry
    return "person", "entrypoint %s, kind %s" % (entry or "?", data.get("kind") or "?")


def note_skip(state_dir, now, reason, name="last-skip.json"):
    """Record the last skip, so a hook that never runs is visible from its state folder.
    `name` lets a caller keep an "unknown" session in its own file, so an ordinary skip after it
    does not overwrite the one that means the hook may be blind. model-watch-start.py does this;
    clean-sessions-start.py still writes every skip to last-skip.json."""
    try:
        os.makedirs(state_dir, exist_ok=True)
        tmp = os.path.join(state_dir, name + ".tmp")
        with open(tmp, "w") as fh:
            json.dump({"at": now, "at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
                       "reason": reason}, fh)
        os.replace(tmp, os.path.join(state_dir, name))
    except OSError:
        pass
