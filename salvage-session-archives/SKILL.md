---
model: sonnet
name: salvage-session-archives
description: Mine a project's leftover session material (old .jsonl transcripts, subagent transcripts, and orphaned scratch folders from sessions that crashed or ended without a proper close), sort every net-new find into one of three buckets (a rule for CLAUDE.md, an open item for TODO.md, or content worth its own file), show the user the sorted list and write only what they approve, then zip the leftovers into an archive and delete the originals. Also called by close-session when it sees leftovers from other sessions piling up. Use when the user says "salvage the session archives", "extract leftover transcripts", "collect important information from the leftover folders", "mine the leftovers".
disable-model-invocation: false
---

# Salvage session archives for a project

Goal: recover any durable knowledge that lives in leftover session material but never made it into the project, put each piece where it belongs, then clean up without losing the originals for good.

Five stages, always in this order: **find, mine, sort, review, clean up.** Nothing is written to the project before the review, and nothing is deleted before it is archived.

The Claude Code harness writes a transcript for every session into auto-named "leftover folders" with dashed paths (e.g. `~/.claude/projects/-Users-<username>--claude-projects-<ProjectName>/`). This is by design: resume and continue read them, and `cleanupPeriodDays` in `settings.json` decides when the harness deletes them. Scratch folders are different: Claude Code does not track the files a session makes, so they stay on disk until something deletes them. Sessions that ended with a proper end-of-session close already distilled their content and emptied their own scratch, but crashes, premature exits, subagent runs, and quietly-discovered gotchas leave salvageable material behind.

## When to run

- User asks to salvage / collect / extract / mine session archives, leftover folders, or leftovers.
- After a crash or a session that ended without the `close-session` skill.
- The `close-session` skill calls it when it finds leftovers from other sessions (see "Called from close-session" below).
- End-of-quarter cleanup pass across multiple projects.

## Called from close-session

When the `close-session` skill invokes this skill, it passes the project name, so skip the guessing in step 1. Everything else runs the same, including the review in step 5: a close never writes salvaged material or deletes leftovers without the user's yes. If the user says "not now", stop after step 2, report what is waiting ("N transcripts and M scratch folders, oldest from <date>"), and hand control back to the close.

## Steps

### 1. Identify the project from the current working directory

Do NOT ask the user which project to work on. Derive `<project_name>` from the current working directory (`pwd`). Handle these cases:

- `pwd` is `~/.claude/projects/<ProjectName>/` → use `<ProjectName>` directly. This is the canonical project directory.
- `pwd` is the project's source repo (anywhere on disk) or a subdir of it → use the repo directory's basename as `<ProjectName>`. The canonical project directory is `~/.claude/projects/<ProjectName>/`.
- `pwd` is a dash-prefixed leftover folder like `~/.claude/projects/-Users-<username>--claude-projects-<ProjectName>/` → use `<ProjectName>` (the trailing segment after the last `-`).
- `pwd` is `~/.claude` itself or any other location that doesn't clearly map to a project → only in this case, list `~/.claude/projects/` and ask the user which project to target (show the 3-4 most recently-touched via `ls -lt`).

State the inferred project name in one sentence before continuing, so the user can redirect if needed. Then proceed without waiting for confirmation.

### 2. Find: list every leftover for that project

**Skip the session that is running now.** Its transcript is still being written and its scratch is still in use: the current session's `.jsonl` (match `$CLAUDE_SESSION_ID` in the file name, or failing that the file modified in the last few minutes) and the current `$CLAUDE_JOB_DIR`. Also skip anything modified in the last hour, since it may belong to a parallel session that is still open.

**Transcripts.**
Run `find ~/.claude -maxdepth 3 -type d -iname "*<project_name>*"` and inspect the results. Real leftover folders are the dash-prefixed ones (Claude Code encodes each session's working-directory path into the folder name, replacing every `/` with `-`, so a `-Users-<username>-...` prefix is just your `$HOME` dash-encoded). For example:
- `~/.claude/projects/-Users-<username>--claude-projects-<ProjectName>/` (main transcripts)
- `~/.claude/projects/-Users-<username>--claude-worktrees-*<ProjectName>*/` (worktree-session transcripts)
- `~/.claude/projects/-Users-<username>-...-<ProjectName>/` (transcripts from running Claude inside the project's source repo, wherever it lives)

Inside each leftover folder, look for `*.jsonl` files at the top level (one per session) and `subagents/*.jsonl` (research that may never have surfaced to the main transcript).

**Scratch folders.** Look for the temp work that sessions on this project left behind:
- Background-job scratch: `$CLAUDE_JOB_DIR/tmp` folders of OTHER jobs whose working directory was this project. A job's folder name carries its job id; never touch the current one.
- Scratch inside the project: a `.scratch/` folder if the project uses one, plus stray `tmp*`, `scratch*`, `*.bak` or `*_old*` items at the top of the project dir and the source repo. List these, do not guess: a file that would have to be rebuilt to redo the work is not scratch.

The canonical `<ProjectName>/` folder (the one containing `CLAUDE.md`) is NOT a leftover folder. Never touch it during this step.

Note sizes and modification dates so the next step can prioritise the largest and most recent material. If nothing is found, say so in one line and stop: there is nothing to salvage.

### 3. Read what the project already knows

Read `~/.claude/projects/<project_name>/CLAUDE.md` and `~/.claude/projects/<project_name>/TODO.md` in full, and list the other files in that folder. These are the canonical truth. Everything the salvage pass produces must be compared against them before being written back.

If either file is missing, note that: the salvage may be unusually large because nothing has been distilled yet.

### 4. Mine and sort: spawn a subagent that writes a DRAFT, never the project files

Do NOT read the .jsonl files inline: they are often over 1 MB each and burn the main context. Delegate via the Agent tool (`subagent_type: general-purpose`). Brief the subagent with:

- Absolute paths of every transcript and scratch folder from step 2.
- Absolute paths of the canonical `CLAUDE.md`, `TODO.md`, and the project folder listing.
- What to extract: technical facts, decisions with reasoning, gotchas and failed attempts, smoke-test commands and one-liners, API quirks, env-specific behavior, open tasks or promises that were never finished, and drafted content (messages, specs, analysis, code that is not in the repo).
- What to EXCLUDE: anything already covered in CLAUDE.md, TODO.md or an existing file, intermediate conclusions that were later corrected within the same session, and generic chitchat.
- **Sort every find into exactly one bucket:**
  - **Rule** → goes to `CLAUDE.md`. Facts, decisions, gotchas, commands: things future sessions should know.
  - **To-do** → goes to `TODO.md`. Work that was started or promised and not finished, with a suggested bucket (Active, Queued, Parked).
  - **File** → goes to its own file in the project folder. Anything too long for a bullet: a drafted message, a spec, an analysis, a useful script. Give a proposed file name and copy the content out of the transcript or scratch file verbatim.
- Output instructions: write everything to ONE draft file, `<project folder>/salvage_draft_<YYYY-MM-DD>.md`, with three sections (`## Rules`, `## To-dos`, `## Files`). Number every item. Each item carries one line on where it came from (session date and file). Tight bullets, organized by topic within each section.
  Plain language: no em dashes, no AI-signal vocabulary (no "crucial", no "delve"), straight quotes.
- **The subagent must not edit CLAUDE.md, TODO.md or any other project file.** The draft is its only output.
- Reporting back: count per bucket, and whether the draft ended up empty.

If the draft is essentially empty, that is a GOOD outcome: previous end-of-session saves already did their job. Note this in the summary and go straight to step 7.

### 5. Cross-check the draft for duplicates AND contradictions

The subagent only sees what it was given and can miss subtle overlaps. After it returns:

1. Grep `CLAUDE.md`, `TODO.md` and the project folder for each distinctive token in the draft (URLs, commands, log strings, file paths, numbers, function names, task wording). **Leave the draft files out of the search**: `grep -rn --exclude='salvage_draft_*'` in the shell, or the glob `!salvage_draft_*` with the search tool. The draft sits in the project folder, so every token matches it and each find would look like a duplicate.
2. Remove near-verbatim duplicates from the draft. Mark contradictions (the draft says one thing, the project says another) so the review can settle them. Keep everything else.
3. Check that no item is in the wrong bucket: a "rule" that is really an unfinished task moves to To-dos, and a "to-do" that is already done moves out.

### 6. Review: show the sorted list and get approval BEFORE writing anything

Present, in this order:
- Project name, and how many transcripts and scratch folders were found.
- Count per bucket after the cross-check, plus duplicates removed (counts only).
- Every item, one short line each, numbered and grouped by bucket. For a File item, give the proposed file name and its first line.
- Each contradiction, with both versions side by side. The project file is usually right (it has been edited more recently), but the user decides.
- The draft file's absolute path, on its own line, so the user can open the full text.

Then ask with `AskUserQuestion`: approve all, or name items to drop or move to another bucket. Apply the answer to the draft, and ask again only if the answer left something open. When nobody is there to answer (a scheduled run), write nothing and leave the draft for the next session to review.

### 7. Write what was approved

- **Rules:** append to `CLAUDE.md` with Edit at a unique anchor at the end of the file (never Write), under a section titled exactly `## Salvaged from session archives` (add to it if it already exists). Format below.
- **To-dos:** add them to `TODO.md` through the `todo` skill (read its SKILL.md), in the bucket the review settled on. Never hand-edit TODO.md, so the cross-project index stays in sync.
- **Files:** write each to the project folder under its approved name. Never overwrite an existing file: pick a new name and say so.
- Resolved contradictions: edit the existing text the way the user chose.
- Delete the draft file once everything in it has been written, and say so.

### 8. Clean up: archive first, then delete

Deleting is permanent, and an archive lets anyone mine these leftovers again later. So, before deleting:

1. Zip every leftover from step 2 (transcript folders and scratch folders, never the canonical folder and never the current session) into one archive:
   `~/.claude/projects/<project_name>/archives/session-leftovers_<YYYY-MM-DD>.tar.gz`
2. Check the archive: list it with `tar -tzf` and compare the file count against what step 2 found. If the counts differ, or tar reported an error, STOP and do not delete anything.
3. Ask the user to confirm the deletion, naming the folders and the archive's absolute path. On yes, delete each leftover by its absolute path (no `cd`). Then run `find` to confirm only the canonical project folder and the archive remain.

If the user prefers to keep the leftovers (e.g. for more mining), stop here and report that the write-back is complete and cleanup is pending.

## Output format for the CLAUDE.md section

```markdown
## Salvaged from session archives

Items below were extracted from older session transcripts and scratch folders (<dates>) and are NOT already covered elsewhere in this file.

### <Topic A>
- One-line fact, with file path / commit hash / command if applicable.
- ...

### <Topic B>
- ...
```

Topic headings are organic: pick names that match the codebase's existing vocabulary, not a fixed taxonomy.

## Final report

One short block: items written per bucket (with the absolute path of each new file on its own line), contradictions settled, duplicates removed, the archive's absolute path, and what was deleted. If the draft was empty, say that the earlier saves already covered everything.

## Gotchas learned from running this skill

- **Don't read .jsonl files inline.** Even 200-line transcripts are often 400+ KB after embedded tool output. Always delegate to a subagent.
- **`subagents/` subfolders are rare** but high-value when present: they contain research that may have only existed as a tool result, never quoted in the main message stream.
- **Never mine or delete the current session.** Its transcript is still being written. The same goes for anything touched in the last hour, which may be a parallel session that is still open.
- **The canonical project folder is the one containing `CLAUDE.md`,** under `~/.claude/projects/<ProjectName>/`. The skill writes to `~/.claude/projects/...` only; it never touches a source repo's tracked files.
- **Cross-check is the load-bearing step.** An early run produced 7 items, of which 3 turned out to be near-duplicates that the subagent missed because each session's transcript looked novel in isolation. Always do step 5 even when the subagent claims everything is new.
- **The review comes before the write.** An earlier version had the subagent append straight to CLAUDE.md and show the user the result afterwards, with only one destination. Finds now go to a draft, sorted into rules, to-dos and files, and nothing reaches the project until the user approves it.
- **Contradictions are rare but real.** If the salvage finds "X behaves as Y" and the doc says "X behaves as Z", the doc is usually right (it's been edited more recently) but ask the user before overwriting either.
- **AI-signal vocabulary creeps in.** Subagents tend to write "crucial", "delve", and em dashes. Sanity-check the draft against the plain-prose rules before the review.
- **Delete only by absolute path, and only after the archive checks out.** The classifier may flag `rm -rf`; running with absolute paths (no `cd`) keeps the prompt clear about what goes. Never delete `~/.claude/projects/<project_name>/`, which is the canonical home.
