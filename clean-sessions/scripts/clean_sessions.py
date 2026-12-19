#!/usr/bin/env python3
"""Clean the background-session list (the agent view) by three age rules.

WHAT IT DOES
------------
Reads `claude agents --json --all`, which lists every background session including the
completed ones, and sorts each session into one of three actions:

  remove                  state `done`, and idle for MORE than 3 days. A model reads it first,
                          then names it to `clean-done`
  summarize-then-remove   state `blocked` (shown as "Needs input") or `stopped`, and idle
                          for MORE than 7 days; or a `done` session past its 3 days whose
                          recent messages (or state.json detail) say work is left, or
                          whose job folder holds a document with no true copy in the
                          project, or could not be fully read
  keep                    everything else: `working` (busy or idle), a state this script
                          does not know, a non-background kind, a session with no
                          state.json, a done session idle 3 days or less, a blocked or
                          stopped session idle 7 days or less, and always the session
                          running this script or its hook

"Idle" is measured from `updatedAt` in `~/.claude/jobs/<id>/state.json`, the last time
Claude Code wrote the session's record, or from `lastTerminalAt` when that is later. The
CLI's `startedAt` is creation, not activity, so it decides nothing. All times are UTC.

The script does selection, reading and deletion. It never writes a summary: the model
running the clean-sessions skill writes the TODO entry, and `finish` takes that entry,
puts it into the project's TODO.md, reads the file back, and only then runs `claude rm`.
A failed write, or a read-back that does not find the entry, means no deletion.

`claude rm` can refuse (unpushed commits in the session's worktree, a worktree git could
not remove). A refusal is reported and the session is left alone. `--discard-unpushed`
and `--force-remove-worktree` are never passed by this script.

SUBCOMMANDS
    scan [--json]                       classify every session, read-only
    digest                              what a reader needs before removal, read-only: each
                                        session's recent messages and the job files
                                        `claude rm` loses
    clean-done --ids <id> [<id> ...]    `claude rm` the named sessions that are marked `remove`;
                                        it never adds one nobody read
    clean-done --dry-run                what could go, no removal
    finish <id> --entry-file <path> [--todo-file <path>] [--dry-run]
                                        TODO entry, read-back, then `claude rm`
    finish <id> --already-in-todo <text> [--todo-file <path>] [--dry-run]
                                        the TODO already holds <text>: check, then `claude rm`
    finish <id> --nothing-to-keep <reason> [--dry-run]
                                        a done session a reader judged empty: record the
                                        reason, then `claude rm`

EXIT CODES
    0  did what was asked          3  session not found or not eligible
    2  could not read the list     4  TODO write or read-back failed, nothing removed
                                   5  `claude rm` refused or failed (the entry stays)

JSON FIELDS
-----------
Each session carries `action` (`remove`, `summarize-then-remove`, `keep`), `reason`,
`idle_since`, `idle_days`, `project` (`name`, `todo_path`, `mapping`, `ambiguous`,
`candidates`), and for any session that could go also `intent` (its first prompt), `detail`,
`questions` (from `block`/`needs`: question plus options, the recommended one marked by the
session itself), `sub_agents`, `transcript` (`exists`, `first_user_prompt`,
`last_user_prompt`, `last_assistant_texts`, `ask_user_questions`, `last_message`,
`recent_messages`, `last_message_cut`) and `job_files` (`documents` and `notes`, each `path`
relative to `~/.claude/jobs/<id>/tmp/` and `size`, at most 30 listed, `documents_total`,
`notes_total`, `folders`, `incomplete`), which holds only files with no true copy in the
project folder. A Done session sent to Step 3 by its messages also carries `work_left`, the
phrase that flagged it.
"""
import argparse
import collections
import datetime
import filecmp
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

STALE_DAYS = 7.0
# A session that just ended its turn reads `done` while its work may only be paused
# so a done session waits 3 days before it can go.
DONE_WAIT_DAYS = 3.0
# Phrases in a done session's last message that say its work is not finished
# A finished run's "Pick what's next" options are suggestions, so a bare "next" or
# "left" must not fire ("nothing is left running", "no other session is left").
WORK_LEFT = re.compile(
    r"\bnot (?:yet )?(?:installed|pushed|merged|deployed|committed|reviewed|live|sent"
    r"|shipped|released|finished)\b"
    r"|\bnext steps?\b|\bnext session\b|\bnext,? I(?:'|’)?ll\b|\bnext I will\b"
    r"|\b(?:is|are) (?:still )?left\b|\bleft to do\b|\bstill (?:to do|going|open|pending)\b"
    r"|\bunpushed\b|\buncommitted\b|\bresume\b|§ STOPPED",
    re.IGNORECASE)
# --already-in-todo needs a fragment long enough not to match by accident.
MIN_FRAGMENT = 12
REMOVE_STATES = ("done",)
SUMMARIZE_STATES = {"blocked": "needs input", "stopped": "stopped"}
KEEP_STATES = ("working",)
GROUP_HEADING = "### Background sessions removed from the agent list"
ACTIVE_HEADING = re.compile(r"^## .*\bActive\b")
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
EM_DASH = "—"
BOX_DRAWING = re.compile("[─-╿]")
MAX_ENTRY_CHARS = 6000
# The reader is told to read the whole last message, so the scan must not cut it.
# This cap only guards against a pathological message; real last messages are far shorter.
MAX_LAST_MESSAGE = 20000
# A session's job folder goes with `claude rm` while its transcript stays, so a file only
# there is lost. A real document stops the removal; a note or script is usually scratch, so
# a note is only listed for the reader: notes are too common in job folders to stop on.
DOCUMENT_TYPES = (".docx", ".xlsx", ".pptx", ".pdf", ".csv", ".eml", ".drawio")
NOTE_TYPES = (".md", ".txt", ".html")
MAX_JOB_FILES_LISTED = 30
JOB_SKIP_DIRS = frozenset(("__pycache__", "node_modules", "site-packages", "venv"))
PASTED_PREFIX = "pasted-"  # a paste: the transcript holds its content
# The text rows above the last one that are also read: a session can end on a goodbye
# while an open item sits a few rows above it.
RECENT_TEXT_ROWS = 4
NOTHING_LOG = "nothing-to-keep.log"
# Claude Code names a folder's transcript store after the folder's path with every character
# that is not an ASCII letter or digit turned into `-` (`/home/pat lee` -> `-home-pat-lee`,
# `C:\Users\Pat` -> `C--Users-Pat`). The todo skill's rollup uses the same rule.
STORE_UNSAFE = re.compile(r"[^A-Za-z0-9]")
# The cross-project index lives in the transcript store of the home folder itself.
INDEX_STORE = STORE_UNSAFE.sub("-", os.path.expanduser("~"))
# The folder under the home folder that holds code repositories. A session whose cwd is
# `<home>/<REPOS_DIR>/<X>/...` maps to the project folder `~/.claude/projects/<X>`.
REPOS_DIR = "PycharmProjects"
# Who decides about a session the script will not remove, as its messages name them.
DECIDER = "the user"
# User rows the harness writes rather than the person: tags, and a skill's injected body.
HARNESS_PREFIXES = ("<", "Base directory for this skill")


class Paths(object):
    """Every path the script touches, rooted so tests can point it at a temp tree."""

    def __init__(self, home=None):
        self.home = home or os.path.expanduser("~")
        self.claude = os.path.join(self.home, ".claude")
        self.jobs = os.path.join(self.claude, "jobs")
        self.projects = os.path.join(self.claude, "projects")
        self.pycharm = os.path.join(self.home, REPOS_DIR)
        self.index_todo = os.path.join(self.projects, INDEX_STORE, "TODO.md")


# ---------------------------------------------------------------------------
# Reading the list and the per-session record
# ---------------------------------------------------------------------------

def claude_binary(env=None):
    """The `claude` executable: PATH first, then the path Claude Code exports."""
    env = os.environ if env is None else env
    found = shutil.which("claude")
    if found:
        return found
    exe = env.get("CLAUDE_CODE_EXECPATH")
    if exe and os.path.isfile(exe) and os.access(exe, os.X_OK):
        return exe
    return os.path.join(os.path.expanduser("~"), ".local", "bin", "claude")


def load_sessions(run=subprocess.run, claude="claude"):
    """The list from `claude agents --json --all`, or raise RuntimeError."""
    try:
        p = run([claude, "agents", "--json", "--all"], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60)
    except FileNotFoundError:
        raise RuntimeError("the `claude` command was not found (%s)" % claude)
    except subprocess.TimeoutExpired:
        raise RuntimeError("`claude agents --json --all` did not answer within 60 seconds")
    if p.returncode != 0:
        raise RuntimeError("`claude agents --json --all` exited %d" % p.returncode)
    try:
        data = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError("`claude agents --json --all` did not print JSON")
    if not isinstance(data, list):
        raise RuntimeError("`claude agents --json --all` did not print a list")
    return [s for s in data if isinstance(s, dict)]


def parse_iso(value):
    """An ISO-8601 string (with Z or an offset) as an aware UTC datetime, else None."""
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc)


def state_reader(paths):
    """A function job_id -> the parsed state.json dict, or None when there is none."""
    def read(job_id):
        if not safe_id(job_id):
            return None
        path = os.path.join(paths.jobs, job_id, "state.json")
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None
    return read


def idle_since(state):
    """The later of updatedAt and lastTerminalAt, as an aware datetime, or None."""
    if not isinstance(state, dict):
        return None
    stamps = [parse_iso(state.get("updatedAt")), parse_iso(state.get("lastTerminalAt"))]
    stamps = [s for s in stamps if s is not None]
    return max(stamps) if stamps else None


def self_identity(env=None, job_id=None, session_id=None, pathmod=None):
    """(job id, session id) of the session running this code, from args or env. The job folder
    is read with the system's own path rules (`pathmod`), so a trailing `\\` on Windows still
    gives the id; tests pass `ntpath`."""
    env = os.environ if env is None else env
    pathmod = pathmod or os.path
    job_dir = env.get("CLAUDE_JOB_DIR") or ""
    seps = pathmod.sep + (pathmod.altsep or "")
    job = job_id or (pathmod.basename(job_dir.rstrip(seps)) if job_dir else None)
    sess = session_id or env.get("CLAUDE_CODE_SESSION_ID") or None
    return job or None, sess or None


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def classify(sessions, read_state, now=None, self_job=None, self_session=None,
             stale_days=STALE_DAYS, done_wait_days=DONE_WAIT_DAYS):
    """One row per session with `action` (remove / summarize-then-remove / keep), a
    plain `reason`, and the idle date where one was read."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rows = []
    for s in sessions:
        sid = s.get("id")
        row = {
            "id": sid, "name": s.get("name") or "", "state": s.get("state"),
            "status": s.get("status"), "cwd": s.get("cwd") or "",
            "session_id": s.get("sessionId"), "kind": s.get("kind"),
            "idle_since": None, "idle_days": None, "action": "keep", "reason": "",
        }
        rows.append(row)
        if not safe_id(sid):
            row["reason"] = "unusual id, left alone"
            continue
        if s.get("kind") != "background":
            row["reason"] = "not a background session"
            continue
        if (self_job and sid == self_job) or (self_session and s.get("sessionId") == self_session):
            row["reason"] = "this is the session running the cleanup"
            continue
        state = s.get("state")
        if state in KEEP_STATES:
            row["reason"] = "working (%s)" % (s.get("status") or "no status")
            continue
        if state in REMOVE_STATES:
            rec = read_state(sid)
            if rec is None:
                row["reason"] = "done, but it has no state.json so its age is unknown"
                continue
            since = idle_since(rec)
            if since is None:
                row["reason"] = "done, but state.json has no readable updatedAt"
                continue
            days = (now - since).total_seconds() / 86400.0
            row["idle_since"] = since.isoformat()
            row["idle_days"] = round(days, 2)
            if days > done_wait_days:
                row["action"] = "remove"
                row["reason"] = "done, idle %.1f days (more than %d)" % (days, int(done_wait_days))
            else:
                row["reason"] = "done, idle %.1f days (%d or fewer)" % (days, int(done_wait_days))
            continue
        if state not in SUMMARIZE_STATES:
            row["reason"] = "state %r is not one this cleanup knows" % (state,)
            continue
        rec = read_state(sid)
        if rec is None:
            row["reason"] = "%s, but it has no state.json so its idle time is unknown" % state
            continue
        since = idle_since(rec)
        if since is None:
            row["reason"] = "%s, but state.json has no readable updatedAt" % state
            continue
        days = (now - since).total_seconds() / 86400.0
        row["idle_since"] = since.isoformat()
        row["idle_days"] = round(days, 2)
        label = SUMMARIZE_STATES[state]
        if days > stale_days:
            row["action"] = "summarize-then-remove"
            row["reason"] = "%s, idle %.1f days (more than %d)" % (label, days, int(stale_days))
        else:
            row["reason"] = "%s, idle %.1f days (%d or fewer)" % (label, days, int(stale_days))
    return rows


# ---------------------------------------------------------------------------
# Project mapping
# ---------------------------------------------------------------------------

def _under(path, parent, pathmod=os.path):
    """The first path component of `path` below `parent`, or None. It uses the platform's
    own path rules (`pathmod`), so a Windows path splits on `\\` too; tests pass `ntpath`."""
    try:
        rel = pathmod.relpath(pathmod.normpath(path), pathmod.normpath(parent))
    except ValueError:  # Windows: another drive
        return None
    if rel in (pathmod.curdir, pathmod.pardir) or rel.startswith(pathmod.pardir + pathmod.sep):
        return None
    return rel.split(pathmod.sep, 1)[0]


def resolve_project(paths, cwd):
    """Which TODO.md a session's work belongs to, from its cwd.

    1. `~/.claude/projects/<X>/...` with <X> a real, non-dash-prefixed folder: <X>.
    2. `<home>/<REPOS_DIR>/<X>/...`: the one folder named <X> or Python-Project-<X>;
       zero or several matches is ambiguous and falls to the index, with the candidates.
    3. Anything else: the cross-project index.
    """
    cwd = os.path.normpath(cwd or "")
    first = _under(cwd, paths.projects)
    if first and not first.startswith("-") and os.path.isdir(os.path.join(paths.projects, first)):
        return {"name": first, "todo_path": os.path.join(paths.projects, first, "TODO.md"),
                "mapping": "projects-dir", "ambiguous": False, "candidates": [first]}
    repo = _under(cwd, paths.pycharm)
    if repo:
        wanted = {repo, "Python-Project-" + repo}
        try:
            names = sorted(os.listdir(paths.projects))
        except OSError:
            names = []
        hits = [n for n in names if n in wanted and os.path.isdir(os.path.join(paths.projects, n))]
        if len(hits) == 1:
            return {"name": hits[0], "todo_path": os.path.join(paths.projects, hits[0], "TODO.md"),
                    "mapping": "pycharm", "ambiguous": False, "candidates": hits}
        return {"name": None, "todo_path": paths.index_todo, "mapping": "cross-project",
                "ambiguous": True, "candidates": hits,
                "note": "repo %r matched %d project folders" % (repo, len(hits))}
    return {"name": None, "todo_path": paths.index_todo, "mapping": "cross-project",
            "ambiguous": False, "candidates": []}


# ---------------------------------------------------------------------------
# What the session was doing: state.json and the transcript tail
# ---------------------------------------------------------------------------

def encoded_cwd(cwd):
    """The transcript store folder name: cwd with every character that is not an ASCII letter
    or digit turned into `-` (STORE_UNSAFE): `/Users/<you>/.claude/projects/my_app` is stored
    under `-Users-<you>--claude-projects-my-app`."""
    return STORE_UNSAFE.sub("-", cwd or "")


def transcript_path(paths, cwd, session_id):
    if not session_id or not SAFE_ID.match(str(session_id)):
        return None
    return os.path.join(paths.projects, encoded_cwd(cwd), "%s.jsonl" % session_id)


def questions_from_state(state):
    """[{question, options:[...]}] from block.questions, else from `needs`."""
    out = []
    block = (state or {}).get("block") or {}
    for q in block.get("questions") or []:
        if not isinstance(q, dict):
            continue
        opts = []
        for o in q.get("options") or []:
            if isinstance(o, dict):
                label = printable(o.get("label"))
                desc = printable(o.get("description"))
                opts.append(label + (": " + desc if desc else ""))
            else:
                opts.append(printable(o))
        out.append({"question": printable(q.get("question")), "options": opts})
    needs = (state or {}).get("needs")
    if not out and isinstance(needs, str) and needs.strip():
        out.append({"question": printable(needs), "options": []})
    return out


def _text_blocks(content):
    if isinstance(content, str):
        return [content]
    out = []
    if isinstance(content, list):
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str):
                out.append(b["text"])
    return out


def read_transcript_tail(path, max_assistant=3, max_chars=1500):
    """The end of a session transcript: the last human prompt, the last few assistant
    texts (oldest first), and the last AskUserQuestion. Missing file: exists False."""
    info = {"path": path, "exists": False, "last_timestamp": None, "first_user_prompt": None,
            "last_user_prompt": None, "last_assistant_texts": [], "ask_user_questions": [],
            "last_message": "", "recent_messages": [], "last_message_cut": False}
    if not path or not os.path.isfile(path):
        return info
    info["exists"] = True
    assistant_texts = []
    last_ask = None
    text_rows = collections.deque(maxlen=RECENT_TEXT_ROWS + 1)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if row.get("timestamp"):
                    info["last_timestamp"] = row["timestamp"]
                msg = row.get("message") or {}
                content = msg.get("content") if isinstance(msg, dict) else None
                if row.get("type") == "user":
                    # A human prompt. Harness-injected user rows (tool results, task
                    # notifications, a skill's body) are skipped.
                    texts = [t for t in _text_blocks(content) if t.strip()
                             and not t.lstrip().startswith(HARNESS_PREFIXES)]
                    if texts:
                        prompt = texts[-1][:max_chars]
                        if info["first_user_prompt"] is None:
                            info["first_user_prompt"] = prompt
                        info["last_user_prompt"] = prompt
                elif row.get("type") == "assistant":
                    texts = [t for t in _text_blocks(content) if t.strip()]
                    assistant_texts.extend(t[:max_chars] for t in texts)
                    if texts:
                        text_rows.append("\n".join(texts))
                    if isinstance(content, list):
                        for b in content:
                            if (isinstance(b, dict) and b.get("type") == "tool_use"
                                    and b.get("name") == "AskUserQuestion"):
                                last_ask = b.get("input")
    except OSError:
        return info
    info["last_assistant_texts"] = assistant_texts[-max_assistant:]
    rows = list(text_rows)
    info["last_message"] = rows[-1][:MAX_LAST_MESSAGE] if rows else ""
    info["recent_messages"] = [r[:MAX_LAST_MESSAGE] for r in rows[:-1]]
    info["last_message_cut"] = any(len(r) > MAX_LAST_MESSAGE for r in rows)
    if isinstance(last_ask, dict):
        info["ask_user_questions"] = questions_from_state({"block": last_ask})
    return info


def work_left(text):
    """The phrase in `text` that says work is left, or None."""
    m = WORK_LEFT.search(text or "")
    return m.group(0) if m else None


def flag_done_with_work_left(rows, paths, read_state):
    """A done session past the wait whose recent messages, or its state.json detail, say
    work is left is not removed outright: like a stale stopped session, its next steps go
    into the project's TODO.md first (`finish`). Reads only the `remove` rows' transcripts."""
    for row in rows:
        if row["action"] != "remove":
            continue
        state = read_state(row["id"]) or {}
        tail = read_transcript_tail(transcript_path(paths, row.get("cwd"), row.get("session_id")))
        phrase = None
        for text in [tail["last_message"]] + tail["recent_messages"][::-1] + [printable(state.get("detail"))]:
            phrase = work_left(text)
            if phrase:
                break
        if phrase:
            row["action"] = "summarize-then-remove"
            row["work_left"] = phrase
            row["reason"] += '; its recent messages say work is left ("%s")' % phrase
    return rows


def _project_files(project_dir, cache):
    """Regular files under the project folder by (name, size), built once per folder. A
    symlink is not kept: it can point into the job folder that is about to be deleted."""
    if project_dir not in cache:
        found = {}
        for root, dirs, names in os.walk(project_dir):
            dirs[:] = [d for d in dirs if d not in JOB_SKIP_DIRS and not d.startswith(".")]
            for name in names:
                path = os.path.join(root, name)
                try:
                    info = os.lstat(path)
                except OSError:
                    continue
                if stat.S_ISREG(info.st_mode):
                    found.setdefault((name, info.st_size), []).append(path)
        cache[project_dir] = found
    return cache[project_dir]


def _has_true_copy(full, name, size, project_dir, cache, job_base):
    """Same name, same size and the same bytes in this session's own project folder, and not
    inside the job folder that is about to go: a name-and-size match can hide different
    content.
    No project (an unmapped session) means no copy, and an
    unreadable candidate is no copy, so doubt keeps the session."""
    if not project_dir:
        return False
    job_root = os.path.realpath(job_base) + os.sep
    for candidate in _project_files(project_dir, cache).get((name, size), []):
        if os.path.realpath(candidate).startswith(job_root):
            continue
        try:
            if filecmp.cmp(full, candidate, shallow=False):
                return True
        except OSError:
            continue
    return False


def job_files(paths, job_id, project_dir, cache):
    """The files in a session's job folder that `claude rm` would lose: documents and notes
    with no true copy in the project folder, counted per top folder. An access error sets
    `incomplete`, because unread is not the same as empty; a missing folder is just empty."""
    result = {"documents": [], "notes": [], "documents_total": 0, "notes_total": 0,
              "folders": {}, "incomplete": False}
    if not safe_id(job_id):
        return result

    def on_walk_error(exc):
        if not isinstance(exc, FileNotFoundError):
            result["incomplete"] = True

    base = os.path.join(paths.jobs, job_id, "tmp")
    for root, dirs, names in os.walk(base, onerror=on_walk_error):
        dirs[:] = sorted(d for d in dirs if d not in JOB_SKIP_DIRS and not d.startswith("."))
        for name in sorted(names):
            if name.startswith(PASTED_PREFIX):
                continue
            ext = os.path.splitext(name)[1].lower()
            kind = ("documents" if ext in DOCUMENT_TYPES
                    else "notes" if ext in NOTE_TYPES else None)
            if not kind:
                continue
            full = os.path.join(root, name)
            try:
                size = os.path.getsize(full)
            except FileNotFoundError:
                continue
            except OSError:
                result["incomplete"] = True
                continue
            if _has_true_copy(full, name, size, project_dir, cache, base):
                continue
            listed, top = _listed_path(os.path.relpath(full, base))
            result[kind + "_total"] += 1
            result["folders"][top] = result["folders"].get(top, 0) + 1
            if len(result[kind]) < MAX_JOB_FILES_LISTED:
                result[kind].append({"path": listed, "size": size})
    return result


def _listed_path(rel, pathmod=None):
    """(the path written with `/`, its top folder or ".") for a path relative to the job folder.
    `/` on every system, as the help text writes it, so the output reads the same; the path is
    split with the system's own rules (`pathmod`), and tests pass `ntpath`."""
    pathmod = pathmod or os.path
    if pathmod.altsep:
        rel = rel.replace(pathmod.altsep, pathmod.sep)
    parts = rel.split(pathmod.sep)
    return "/".join(parts), (parts[0] if len(parts) > 1 else ".")


def _row_project_dir(project):
    """A session's own project folder, or None when it maps to no project."""
    return os.path.dirname(project["todo_path"]) if project.get("name") else None


def flag_done_with_job_documents(rows, paths, cache):
    """A plain done session whose job folder holds a document with no true copy in the
    project, or could not be fully read, goes through Step 3."""
    for row in rows:
        if row["action"] != "remove":
            continue
        files = job_files(paths, row["id"], _row_project_dir(resolve_project(paths, row.get("cwd"))),
                          cache)
        row["job_files"] = files
        if files["documents"]:
            row["action"] = "summarize-then-remove"
            row["reason"] += ("; its job folder holds %d document(s) with no copy in the project (%s)"
                              % (files["documents_total"], printable(files["documents"][0]["path"])))
        if files["incomplete"]:
            row["action"] = "summarize-then-remove"
            row["reason"] += "; part of its job folder could not read, so the check is incomplete"
    return rows


def enrich(rows, paths, read_state, with_transcript=True, cache=None):
    """Add project, questions and context to every session that could go; a reader needs
    the same fields for all of them."""
    cache = {} if cache is None else cache
    for row in rows:
        row["project"] = resolve_project(paths, row.get("cwd"))
        if row["action"] == "keep":
            continue
        if "job_files" not in row:
            row["job_files"] = job_files(paths, row["id"], _row_project_dir(row["project"]), cache)
        state = read_state(row["id"]) or {}
        row["intent"] = printable(state.get("intent"))[:600]
        row["detail"] = printable(state.get("detail"))[:300]
        row["questions"] = questions_from_state(state)
        row["sub_agents"] = [printable(f.get("label")) for f in (state.get("fan") or [])
                             if isinstance(f, dict) and f.get("label")]
        if with_transcript:
            row["transcript"] = read_transcript_tail(
                transcript_path(paths, row.get("cwd"), row.get("session_id")))
    return rows


# ---------------------------------------------------------------------------
# Removal
# ---------------------------------------------------------------------------

def rm_session(run, claude, sid, dry_run=False):
    """`claude rm <id>` once. Never a discard or force flag. Returns a result dict."""
    argv = [claude, "rm", sid]
    if dry_run:
        return {"id": sid, "result": "dry-run", "message": "would run: claude rm %s" % sid}
    try:
        p = run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=120)
    except FileNotFoundError:
        return {"id": sid, "result": "failed", "message": "the `claude` command was not found"}
    except subprocess.TimeoutExpired:
        return {"id": sid, "result": "failed", "message": "claude rm did not finish in 120 s"}
    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    if p.returncode == 0:
        return {"id": sid, "result": "removed", "message": printable(out)[:300]}
    if "--discard-unpushed" in out:
        return {"id": sid, "result": "refused-unpushed",
                "message": "the worktree has unpushed commits; %s decides. claude rm said: "
                           % DECIDER + printable(out)[:400]}
    if "--force-remove-worktree" in out:
        return {"id": sid, "result": "refused-worktree",
                "message": "the worktree could not be removed; %s decides. claude rm said: "
                           % DECIDER + printable(out)[:400]}
    return {"id": sid, "result": "failed",
            "message": "claude rm exited %d: %s" % (p.returncode, printable(out)[:400])}


def clean_done(rows, run, claude, dry_run=False, only=None):
    """Remove each `remove` row, one `claude rm` each, and return the results. With `only`,
    just those ids: a named session that is not marked `remove` stays and is reported, and a
    session nobody named stays silently, since nobody read it."""
    results = []
    if only is not None:
        by_id = {r["id"]: r for r in rows if isinstance(r["id"], str)}
        for sid in only:
            row = by_id.get(sid)
            if row is None or row.get("action") != "remove":
                results.append({"id": printable(sid), "result": "not-eligible", "name": "",
                                "message": printable(row["reason"]) if row else "not on the list"})
        rows = [r for r in rows if r["id"] in only]
    for row in rows:
        if row.get("action") != "remove":
            continue
        res = rm_session(run, claude, row["id"], dry_run=dry_run)
        res["name"] = row.get("name", "")
        results.append(res)
    return results


# ---------------------------------------------------------------------------
# The TODO entry
# ---------------------------------------------------------------------------

def validate_entry(text, sid):
    """Problems with a TODO entry the model wrote, as a list of strings (empty = fine)."""
    problems = []
    body = (text or "").strip("\n")
    if not body.strip():
        return ["the entry is empty"]
    if len(body) > MAX_ENTRY_CHARS:
        problems.append("the entry is longer than %d characters" % MAX_ENTRY_CHARS)
    lines = body.split("\n")
    if not re.match(r"^- \[ \] \S", lines[0]):
        problems.append("the first line must start with `- [ ] ` followed by text")
    for n, line in enumerate(lines[1:], start=2):
        if not line.strip():
            problems.append("line %d is blank; a blank line ends the item" % n)
        elif not re.match(r"^ {2,}\S", line):
            problems.append("line %d must be a sub-bullet indented by two spaces" % n)
    if sid and sid not in body:
        problems.append("the entry does not name the session id %s" % sid)
    if EM_DASH in body:
        problems.append("the entry contains an em dash; use a comma, a colon or a period")
    if BOX_DRAWING.search(body):
        problems.append("the entry contains box-drawing characters")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", body):
        problems.append("the entry contains control characters")
    return problems


def empty_template(project_name, date):
    """The blank per-project TODO.md from the todo skill's todo-format.md (headings
    keep the format's own em dashes, which the todo skill reads)."""
    title = project_name or "Project"
    return (
        "# %s — TODO\n\n"
        "Per-project todo list. Created %s as a blank project todo list. Cross-linked from the "
        "global cross-project TODO at `~/.claude/projects/%s/TODO.md`.\n\n"
        "Maintenance rule: when state moves, update this file AND the project `CLAUDE.md` "
        "(and the cross-project index) in the same turn.\n\n"
        "State buckets (in order of relevance):\n"
        "1. **Active — concrete next steps now**\n"
        "2. **Queued — agreed, awaiting %s's go-ahead**\n"
        "3. **Parked / on hold — don't propose unsolicited**\n"
        "4. **Live (monitor only) — no action unless something breaks**\n"
        "5. **Advisory — delivered, dormant unless re-engaged**\n\n"
        "---\n\n"
        "## 1. Active — concrete next steps now\n\n"
        "## 2. Queued — agreed, awaiting go-ahead (do not start unsolicited)\n\n"
        "## 3. Parked / on hold — don't propose unsolicited\n\n"
        "## 4. Live (monitor only) — no action unless something breaks\n\n"
        "## 5. Advisory — delivered, dormant unless re-engaged\n\n"
        "---\n\n"
        "## How to keep this file useful\n\n"
        "- When you finish an item, strike it (don't delete on first pass, keep one session of "
        "history) and update the matching note in `CLAUDE.md`.\n"
        "- When %s says \"let's pick up X\", move X to Active and write the first concrete "
        "next step.\n"
        "- When state shifts, update this file AND the relevant `CLAUDE.md` entry AND the "
        "cross-project index in the same turn.\n"
        "- Don't duplicate detail from `CLAUDE.md` here. One line per item plus a pointer is "
        "the target.\n"
    ) % (title, date, INDEX_STORE, DECIDER, DECIDER)


def _strip_trailing_blanks(lines):
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


def insert_into_active(todo_text, entry_text):
    """The TODO text with the entry added to the Active bucket.

    A flat bucket gets the item at its end. A bucket that has `### ` groups gets, or
    reuses, a group named GROUP_HEADING at its end and the item goes under it. No Active
    heading raises ValueError, so the caller refuses rather than guessing a place.
    """
    lines = todo_text.split("\n")
    entry_lines = entry_text.strip("\n").split("\n")
    start = next((i for i, l in enumerate(lines) if ACTIVE_HEADING.match(l)), None)
    if start is None:
        raise ValueError("no `## ... Active ...` heading in the TODO file")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    section = lines[start + 1:end]
    grouped = any(l.startswith("### ") for l in section)
    if grouped:
        g = next((i for i, l in enumerate(section) if l.strip() == GROUP_HEADING), None)
        if g is None:
            section = _strip_trailing_blanks(section) + ["", GROUP_HEADING, ""] + entry_lines
        else:
            g_end = next((i for i in range(g + 1, len(section)) if section[i].startswith("### ")),
                         len(section))
            group = _strip_trailing_blanks(section[g:g_end])
            section = section[:g] + group + entry_lines + section[g_end:]
            section = _strip_trailing_blanks(section) if g_end >= len(section) else section
    else:
        section = _strip_trailing_blanks(section)
        if section:
            section.append("")
        section += entry_lines
    tail = lines[end:]
    new_lines = lines[:start + 1] + section + ([""] if tail else []) + tail
    text = "\n".join(new_lines)
    if not text.endswith("\n"):
        text += "\n"
    return text


def write_atomic(path, text):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix=".todo-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def entry_landed(path, entry_text):
    """True when the file on disk now holds the entry's exact lines, read back fresh."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeError):
        return False
    return entry_text.strip("\n") in text


def write_entry(todo_path, entry_text, project_name, today, make_folder=False):
    """Create the file if missing, insert, write atomically, read back. Raises on failure.
    `make_folder`: create the TODO's own folder (one level, never its parents) when it is
    missing; the caller asks for it only for the cross-project index, whose transcript store
    exists only after a session was started in the home folder."""
    if os.path.isdir(todo_path):
        raise OSError("%s is a directory" % todo_path)
    folder = os.path.dirname(todo_path)
    if make_folder and folder and not os.path.isdir(folder):
        os.mkdir(folder)
    if os.path.exists(todo_path):
        with open(todo_path, encoding="utf-8") as fh:
            current = fh.read()
        created = False
    else:
        current = empty_template(project_name, today)
        created = True
    updated = insert_into_active(current, entry_text)
    write_atomic(todo_path, updated)
    if not entry_landed(todo_path, entry_text):
        raise OSError("the entry was written but a fresh read of %s does not show it" % todo_path)
    return created


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def gather(run, claude, paths, now, self_job, self_session, with_transcript):
    sessions = load_sessions(run, claude)
    read_state = state_reader(paths)
    rows = classify(sessions, read_state, now, self_job, self_session)
    rows = flag_done_with_work_left(rows, paths, read_state)
    cache = {}
    rows = flag_done_with_job_documents(rows, paths, cache)
    return enrich(rows, paths, read_state, with_transcript=with_transcript, cache=cache)


def scope_error(args, paths):
    """Why the list commands may not run yet, or None. A scope is always NAMED: `--project X`
    (the folder under ~/.claude/projects whose TODO.md a session maps to, the cross-project
    index included) or `--all`. A removal cannot be undone, so the widest scope is never
    the default."""
    project = getattr(args, "project", None)
    if getattr(args, "all", False) and project:
        return "Name one scope: --project <name> or --all, not both."
    if not getattr(args, "all", False) and not project:
        return ("Name the scope first: --project <name> for one project's sessions (the folder "
                "under ~/.claude/projects), or --all for every project. Ask %s which one."
                % DECIDER)
    # The cross-project index is a valid scope before its folder exists (finish creates it).
    index_store = os.path.basename(os.path.dirname(paths.index_todo))
    if (project and project != index_store
            and not os.path.isdir(os.path.join(paths.projects, project))):
        return "No project folder named %s under %s." % (printable(project), paths.projects)
    return None


def in_scope(rows, args):
    """The rows whose target TODO lives in the named project folder (all rows for --all)."""
    if getattr(args, "all", False):
        return rows
    return [r for r in rows
            if os.path.basename(os.path.dirname(r["project"]["todo_path"])) == args.project]


def cmd_scan(args, run, claude, paths, now, ident, out):
    rows = in_scope(gather(run, claude, paths, now, ident[0], ident[1], with_transcript=True), args)
    if args.json:
        out.write(json.dumps({"generated_at": now.isoformat(), "self": {"job_id": ident[0],
                              "session_id": ident[1]}, "stale_days": STALE_DAYS,
                              "sessions": rows}, indent=2, ensure_ascii=False) + "\n")
        return 0
    counts = {}
    for r in rows:
        counts[r["action"]] = counts.get(r["action"], 0) + 1
    out.write("%d session(s): %s\n" % (len(rows), ", ".join(
        "%d %s" % (counts[k], k) for k in sorted(counts))))
    for r in rows:
        target = r["project"]["todo_path"] if r["action"] == "summarize-then-remove" else ""
        out.write("  %-9s %-22s %-10s %s%s\n" % (
            printable(r["id"])[:9], r["action"], (r["idle_since"] or "")[:10],
            printable(r["name"])[:48], ("  -> " + target) if target else ""))
        out.write("            %s\n" % r["reason"])
    return 0


def readable(value):
    """Text with its line breaks kept and every other control character made a space."""
    return "".join(c if c.isprintable() or c in "\n\t" else " " for c in str(value or ""))


def cmd_digest(args, run, claude, paths, now, ident, out):
    """What a reader needs before anything goes: every session the skill would remove, by
    target TODO, with its recent messages and the job files `claude rm` would lose. Every
    line a session wrote starts with `| `, so quoted text cannot look like these headers."""
    rows = in_scope(gather(run, claude, paths, now, ident[0], ident[1], with_transcript=True), args)
    rows = [r for r in rows if r["action"] != "keep"]
    by_todo = {}
    for r in rows:
        by_todo.setdefault(r["project"]["todo_path"], []).append(r)
    out.write("%d session(s) to read before removing.\n" % len(rows))
    for todo in sorted(by_todo):
        out.write("\n##### %s (%d)\n" % (todo, len(by_todo[todo])))
        for r in by_todo[todo]:
            out.write("\n--- %s | %s | %s | %s | idle since %s\n" % (
                printable(r["id"]), printable(r["name"]), r["state"], r["action"],
                (r["idle_since"] or "")[:10]))
            out.write("WHY: %s\n" % printable(r["reason"]))
            tr = r.get("transcript") or {}
            fields = (("INTENT", r.get("intent")), ("DETAIL", r.get("detail")),
                      ("QUESTIONS", r.get("questions")), ("HELPER AGENTS", r.get("sub_agents")),
                      ("FIRST PROMPT", tr.get("first_user_prompt")),
                      ("LAST PROMPT", tr.get("last_user_prompt")),
                      ("LAST ASKED", tr.get("ask_user_questions")))
            for label, value in fields:
                if value:
                    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    out.write("%s:\n| %s\n" % (label, printable(text)))
            files = r["job_files"]
            for label, key in (("JOB DOCUMENTS, no copy in the project", "documents"),
                               ("JOB NOTES, no copy in the project", "notes")):
                if files[key]:
                    out.write("%s (%d%s): %s\n" % (
                        label, files[key + "_total"],
                        ", not all listed" if files[key + "_total"] > len(files[key]) else "",
                        ", ".join(printable(f["path"]) for f in files[key])))
            if files["folders"]:
                out.write("JOB FILES BY TOP FOLDER: %s\n" % ", ".join(
                    "%s (%d)" % (printable(k), v) for k, v in sorted(files["folders"].items())))
            if files["incomplete"]:
                out.write("JOB FOLDER: could not read all of it\n")
            if not tr.get("exists"):
                out.write("LAST MESSAGES: no transcript on disk\n")
                continue
            out.write("LAST MESSAGES, oldest first%s:\n" % (
                " (cut at %d characters)" % MAX_LAST_MESSAGE if tr.get("last_message_cut") else ""))
            for text in tr.get("recent_messages", []) + [tr.get("last_message")]:
                out.write("".join("| %s\n" % line for line in readable(text).split("\n")))
                out.write("|\n")
    return 0


def cmd_clean_done(args, run, claude, paths, now, ident, out):
    if not args.ids and not args.dry_run:
        out.write("clean-done removes only sessions a reader has read: name them with --ids.\n")
        return 2
    rows = gather(run, claude, paths, now, ident[0], ident[1], with_transcript=False)
    results = clean_done(rows, run, claude, dry_run=args.dry_run, only=args.ids)
    if not results:
        out.write("No done background sessions to remove.\n")
        return 0
    for res in results:
        out.write("  %-9s %-16s %s\n" % (res["id"], res["result"], res["message"]))
    out.write("%d done session(s): %s\n" % (len(results), ", ".join(
        "%d %s" % (sum(1 for r in results if r["result"] == k), k)
        for k in sorted(set(r["result"] for r in results)))))
    return 0


def cmd_finish(args, run, claude, paths, now, ident, out, err):
    rows = gather(run, claude, paths, now, ident[0], ident[1], with_transcript=False)
    row = next((r for r in rows if r["id"] == args.id), None)
    if row is None:
        err.write("Session %s is not on the list.\n" % args.id)
        return 3
    # A plain done session is eligible too: reading it can find something worth keeping.
    if row["action"] not in ("summarize-then-remove", "remove"):
        err.write("Session %s is not eligible: %s.\n" % (args.id, row["reason"]))
        return 3
    if (row.get("job_files") or {}).get("incomplete"):
        err.write("Part of the job folder of %s could not be read, and removal deletes it, so the "
                  "session stays. Make it readable, or %s decides.\n" % (args.id, DECIDER))
        return 4
    if sum(map(bool, (args.entry_file, args.already_in_todo, args.nothing_to_keep))) != 1:
        err.write("Pass exactly one of --entry-file, --already-in-todo or --nothing-to-keep.\n")
        return 4
    if args.already_in_todo:
        return finish_already_in_todo(args, row, run, claude, out, err)
    if args.nothing_to_keep:
        return finish_nothing_to_keep(args, row, run, claude, paths, now, out, err)
    try:
        with open(args.entry_file, encoding="utf-8") as fh:
            entry = fh.read()
    except (OSError, UnicodeError) as exc:
        err.write("Could not read the entry file: %s.\n" % exc)
        return 4
    problems = validate_entry(entry, args.id)
    if problems:
        err.write("The entry is not in the TODO item shape:\n")
        for p in problems:
            err.write("  - %s\n" % p)
        return 4
    todo_path = args.todo_file or row["project"]["todo_path"]
    project_name = row["project"]["name"] or os.path.basename(os.path.dirname(todo_path))
    today = now.date().isoformat()
    if args.dry_run:
        out.write("DRY RUN for %s (%s)\n  target: %s%s\n  entry:\n" % (
            args.id, printable(row["name"]), todo_path,
            "" if os.path.exists(todo_path) else "  (would be created from the template)"))
        for line in entry.strip("\n").split("\n"):
            out.write("    %s\n" % line)
        out.write("  then: claude rm %s\n  Nothing was written and nothing was removed.\n" % args.id)
        return 0
    try:
        is_index = os.path.normpath(todo_path) == os.path.normpath(paths.index_todo)
        created = write_entry(todo_path, entry, project_name, today, make_folder=is_index)
    except (OSError, ValueError) as exc:
        err.write("TODO write failed, so the session stays: %s\n" % exc)
        return 4
    out.write("TODO entry landed in %s%s (read back and found).\n" % (
        todo_path, " (file created)" if created else ""))
    res = rm_session(run, claude, args.id)
    out.write("  %-9s %-16s %s\n" % (res["id"], res["result"], res["message"]))
    return 0 if res["result"] == "removed" else 5


def finish_nothing_to_keep(args, row, run, claude, paths, now, out, err):
    """A done session a reader judged to hold nothing worth keeping: the judgement goes in a
    log, then `claude rm`. A blocked or stopped session owes its questions or next actions,
    so it cannot take this route. A log that cannot be written means no deletion."""
    reason = printable(args.nothing_to_keep).strip()
    if row["state"] not in REMOVE_STATES:
        err.write("Session %s is %s: it owes its questions or next actions, so write an entry.\n"
                  % (args.id, row["state"]))
        return 4
    if len(reason) < MIN_FRAGMENT:
        err.write("The reason is under %d characters, too short to mean anything.\n" % MIN_FRAGMENT)
        return 4
    if args.dry_run:
        out.write('DRY RUN: would record "%s" and run claude rm %s. Nothing changed.\n'
                  % (reason, args.id))
        return 0
    log_dir = os.path.join(paths.claude, "hooks", ".clean-sessions")
    try:
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, NOTHING_LOG), "a", encoding="utf-8") as fh:
            fh.write("%s %s %s: %s\n" % (now.date().isoformat(), args.id, printable(row["name"]), reason))
    except OSError as exc:
        err.write("Could not record the judgement, so the session stays: %s\n" % exc)
        return 4
    res = rm_session(run, claude, args.id)
    out.write("  %-9s %-16s %s\n" % (res["id"], res["result"], res["message"]))
    return 0 if res["result"] == "removed" else 5


def finish_already_in_todo(args, row, run, claude, out, err):
    """The follow-up is already written down: prove the TODO file holds the quoted text,
    write nothing, then `claude rm`. Text not found means no deletion."""
    todo_path = args.todo_file or row["project"]["todo_path"]
    fragment = args.already_in_todo.strip()
    if len(fragment) < MIN_FRAGMENT:
        err.write("The quoted text is under %d characters, too short to prove anything.\n"
                  % MIN_FRAGMENT)
        return 4
    try:
        with open(todo_path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeError) as exc:
        err.write("Could not read %s, so the session stays: %s\n" % (todo_path, exc))
        return 4
    if fragment not in text:
        err.write("The quoted text is not in %s, so the session stays. Quote it exactly as "
                  "the file has it, or write an entry with --entry-file.\n" % todo_path)
        return 4
    out.write('The follow-up is already in %s (found "%s"), so nothing was written.\n'
              % (todo_path, printable(fragment)[:120]))
    if args.dry_run:
        out.write("  then: claude rm %s\n  Nothing was removed.\n" % args.id)
        return 0
    res = rm_session(run, claude, args.id)
    out.write("  %-9s %-16s %s\n" % (res["id"], res["result"], res["message"]))
    return 0 if res["result"] == "removed" else 5


def hook_run(run=subprocess.run, env=None, now=None, paths=None, self_session=None):
    """What the SessionStart hook needs in one call: the sessions a model must read before
    they can go. It removes nothing (check, save, then remove, and only a model can check).
    Returns a dict the hook turns into text."""
    env = os.environ if env is None else env
    paths = paths or Paths()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    claude = claude_binary(env)
    self_job, env_session = self_identity(env)
    try:
        rows = gather(run, claude, paths, now, self_job, self_session or env_session,
                      with_transcript=False)
    except RuntimeError as exc:
        return {"error": str(exc), "to_read": [], "kept": 0}
    to_read = [{"id": r["id"], "name": printable(r["name"]), "state": r["state"],
                "idle_since": (r["idle_since"] or "")[:10],
                "project": r["project"]["name"] or "cross-project index",
                "todo_path": r["project"]["todo_path"], "reason": printable(r["reason"])}
               for r in rows if r["action"] != "keep"]
    return {"error": None, "to_read": to_read,
            "kept": sum(1 for r in rows if r["action"] == "keep")}


def main(argv=None, run=subprocess.run, now=None, env=None, paths=None,
         out=None, err=None):
    out = out or sys.stdout
    err = err or sys.stderr
    env = os.environ if env is None else env
    paths = paths or Paths()
    now = now or datetime.datetime.now(datetime.timezone.utc)

    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--self-job", help="job id of the session running this (default: $CLAUDE_JOB_DIR)")
    ap.add_argument("--self-session", help="session id of the session running this "
                                           "(default: $CLAUDE_CODE_SESSION_ID)")
    sub = ap.add_subparsers(dest="cmd")
    p_scan = sub.add_parser("scan", help="classify the sessions in a named scope, read-only")
    p_scan.add_argument("--json", action="store_true")
    p_dig = sub.add_parser("digest", help="everything a reader needs before removal, read-only")
    for p in (p_scan, p_dig):
        p.add_argument("--project", metavar="NAME",
                       help="only sessions whose target TODO is ~/.claude/projects/NAME/TODO.md")
        p.add_argument("--all", action="store_true", help="every project's sessions")
    p_done = sub.add_parser("clean-done", help="claude rm the named done sessions")
    p_done.add_argument("--ids", nargs="+", metavar="ID",
                        help="the sessions a reader has read; nothing else goes")
    p_done.add_argument("--dry-run", action="store_true")
    p_fin = sub.add_parser("finish", help="TODO entry, read-back, then claude rm")
    p_fin.add_argument("id")
    p_fin.add_argument("--entry-file")
    p_fin.add_argument("--already-in-todo", metavar="TEXT",
                       help="the follow-up is already in the TODO: quote it, and the script "
                            "checks the file holds it before removing")
    p_fin.add_argument("--nothing-to-keep", metavar="REASON",
                       help="a done session a reader judged empty: record why, then remove")
    p_fin.add_argument("--todo-file")
    p_fin.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if not args.cmd:
        args.cmd = "scan"
        args.json = False
        args.project, args.all = None, False
    if args.cmd in ("scan", "digest"):
        problem = scope_error(args, paths)
        if problem:
            err.write(problem + "\n")
            return 2

    ident = self_identity(env, args.self_job, args.self_session)
    claude = claude_binary(env)
    try:
        if args.cmd == "scan":
            return cmd_scan(args, run, claude, paths, now, ident, out)
        if args.cmd == "digest":
            return cmd_digest(args, run, claude, paths, now, ident, out)
        if args.cmd == "clean-done":
            return cmd_clean_done(args, run, claude, paths, now, ident, out)
        if args.cmd == "finish":
            if not safe_id(args.id):
                err.write("Unusual session id.\n")
                return 3
            return cmd_finish(args, run, claude, paths, now, ident, out, err)
    except RuntimeError as exc:
        err.write("Could not read the session list: %s.\n" % exc)
        return 2
    return 0


def safe_id(value):
    return isinstance(value, str) and bool(SAFE_ID.match(value))


def printable(value):
    """One line of text with control characters made into spaces."""
    return "".join(c if c.isprintable() or c == " " else " " for c in str(value or ""))


if __name__ == "__main__":
    raise SystemExit(main())
