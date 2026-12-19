# Claude Code maintenance skills

Eight Claude Code skills and two hooks for keeping a project's knowledge and your Claude Code setup healthy over time: orient yourself when you come back to a project, keep its `CLAUDE.md` from bloating, clear old background sessions from the agent view after saving what they still hold, recover anything useful left behind in old session transcripts, turn a helper script Claude wrote into a permanent tool of a skill, improve the development workflow when something slipped past it, compare one of your skills with somebody else's, review your setup against the models you run today, and save a session before it goes idle or grows too large.

Each skill is a self-contained directory (a `SKILL.md`). Claude can invoke one when its description matches what you are doing, or you can ask for it by name. Each hook is a single script under `hooks/`.

## When each one runs

![Maintenance skills flow](docs/maintenance-flow.png)

Source: [docs/maintenance-flow.drawio](docs/maintenance-flow.drawio) (editable in draw.io).

## The skills

- **`project-status`**: cold-start orientation for a project. Gathers git state, open PRs, deploy health, local container status, OpenSpec change progress, unresolved review blockers, and pending items from project memory, then synthesizes a "what is the state of this project right now" report and suggests one next action. Read-only; it never mutates git, the deploy, or your files. Use it when you sit back down on a project after time away.
- **`split-claude-md`**: six-phase `CLAUDE.md` maintenance for a file that has grown too large. Phase 0 deletes what the repository itself answers. Phase A rotates old dated records into monthly archives with an index. Phase B consolidates recurring failure patterns. Phase C extracts stable reference sections to sibling files. Phase D keeps a rule in place and moves only its evidence out, which is the one cut that does not delete a rule. Phase E scopes file-triggered rules to `.claude/rules/` so they leave the always-loaded set entirely. Ships `survey.py`, which measures the file and prints the candidates for phases 0, C, D and E, and `rotate.py` for the Phase A move. No-loss checks run around every cut: `loss_check.py` says where each rule sentence, heading, path and command of the old file went, `pointers.py` confirms every pointer still resolves, and `recall_check.py` asks a fresh session the same questions before and after the split. `rotate.py --undo` restores a run, and `run_tests.py` runs the skill's test suite. The skill body is a short driver; each phase's detail lives in `split-claude-md/reference/`, so a compaction cannot truncate it.
- **`salvage-session-archives`**: mine the Claude Code session-transcript leftover folders for a project, extract durable facts, decisions, and gotchas that never made it into the project's `CLAUDE.md`, cross-check them against what is already documented (duplicates and contradictions), append the genuinely new items under a "Salvaged from session archives" section, then delete the leftover folders. Recovers lost context and cleans up disk in one pass. It asks before deleting anything.
- **`clean-sessions`**: clears old background sessions from the Claude Code agent view by three age rules: a Done session after 3 idle days, a Needs-input or Stopped session after 7. The order is always check, save, remove. A script picks the sessions and prints a digest of what each one would lose (its last messages and the files in its job folder); Claude reads it, writes each open question or next step into that project's `TODO.md`, copies any file worth keeping into the project folder, and proposes rules for `CLAUDE.md` once for your approval. Only then does the script run `claude rm`, after it has read the TODO entry back from disk. A Done session Claude reads and finds nothing worth keeping in goes without an entry: the reason is written to a log instead. Working sessions and the session running the cleanup are never touched. It asks which projects to clean before any scan, except when the start-up hook offers a small set across all projects, and `dry-run` shows what would happen without writing or removing anything. At the end it offers `salvage-session-archives` for the transcripts the removed sessions leave behind. Run `python3 clean-sessions/scripts/test_clean_sessions.py` to check the script.
- **`save-script-to-skill`**: after a skill run where Claude wrote a helper script to finish the job, moves that script into the skill's `scripts/` folder and rewrites the skill's `SKILL.md` so the next run executes the file instead of writing it again. Ships `find_session_scripts.py`, which reads the session transcript to find the skill invoked last and every script written or run after it. It makes the script reusable (arguments instead of session values, no secrets, clear exit codes), runs it once on the same input, and asks when more than one script could be the one.
- **`improve-dev-workflow`**: the continuous-improvement loop for the development process itself. When something reached you or a reviewer that a skill, hook, agent or rule should have caught, it runs Observe, Diagnose, Verify, Learn and Improve: it reads the session transcript, lists each incident with quoted evidence, looks through four lenses (time lost finding things, checks that already exist, tool cost, missing access to a log or service), sorts each cause into one of four classes (process, missing context, weak rule, unreliable code), and fixes it in the smallest place that loads by itself next time. An improvement is done only when each fix has a check that runs and goes red on the miss (a hook, a test, or a replay of the original incident), or is recorded as words-only with the reason. Each step ends on a "Done when" line. `save-context` step 7 (in the multi-phase-skills-framework pack) asks at the end of a session whether to run it, so `close-session` reaches it too. Its efficiency pass (`/improve-dev-workflow efficiency`, and part of every full run) counts what the session did with `scripts/session_facts.py`, checks twelve waste patterns against the work the rules require, and ends on a top three or "nothing worth changing".
- **`compare-skills`**: compares one of your skills, commands or agents with somebody else's on the same topic, feature by feature. It fetches theirs from a GitHub link or a path (with the files it depends on), reads both in full, writes one row per feature with an action for you to confirm (Enhance, Change, Keep mine, Nothing to do) and a note saying what the change would be, and saves the table as `COMPARISON.md`. A Google Sheet with a dropdown per row is optional. It recommends and never edits either skill.
- **`model-fit-review`**: reviews every skill, agent and command under `~/.claude` for text written for older models that now costs a strong model: start gates that stop a run to ask, stale model names and dead tool references, the same sentence pasted many times, files long enough that a compaction drops the step that matters. A script measures the tree, a reader quotes what Anthropic and OpenAI recommend today from their own pages, seven parallel readers apply one rubric, every headline number is checked again, and the result is a report with your decisions first. It recommends and never edits. Use it when a new model family ships.

## The hooks

- **`hooks/clean-sessions-start.py`**: runs when you start or resume Claude Code and lists the background sessions old enough to leave the agent view. It removes nothing: it hands the new session a short note that asks Claude to run the `clean-sessions` skill before the first task, or, when the list is long, after your first task and one project at a time. It stays silent in headless `claude -p` runs (it reads the session file through `hooks/_session_entrypoint.py`, which ships beside it), runs at most once an hour, and never blocks a launch. Set `CLAUDE_CLEAN_SESSIONS_OFF=1` to turn it off, or `CLAUDE_CLEAN_SESSIONS_THROTTLE_HOURS` to change the hour. It keeps its last run and log in a `.clean-sessions` folder inside your Claude Code hooks folder.
- **`hooks/session-idle-guard.py`**: keeps a session saved and stops work on a cold, stale session. It runs on two events.
  - On each prompt, it measures how long the session was idle. After 50 minutes idle it asks Claude to run the `close-session` skill, print a saved line and stop. After an hour idle it refuses the prompt and asks you to start a fresh session, because the one-hour prompt cache has expired. The `close-session`, `save-context` and `improve-dev-workflow` commands always go through, and appending `#continue-anyway` to a prompt lets it through.
  - In a background or remote session nothing is closed for you, and after an hour idle the prompt is still refused, before any model call, so a cold session costs nothing until you choose. The message shows your choices: start a fresh session with the `new-session` command, or resend the prompt with `#continue-anyway`.
  - At the end of each turn, it asks Claude to run the `save-context` skill when the session grew by 200,000 tokens since the last save, first passed 600,000 tokens, or has not been saved for four hours. Past 500,000 tokens it shows one reminder to close the session before you walk away.
  - A finished background task (a `<task-notification>` prompt) counts as activity and is never blocked.

  Set `CLAUDE_IDLE_GUARD_OFF=1` to turn it off, or `CLAUDE_IDLE_GUARD_NO_SAVE=1` to keep the idle bands without the turn-end save. The messages to Claude say "the user"; set `USER` near the top of the script to your own name if you prefer. It keeps one small state file per session in a `.session-idle` folder beside itself.

## Install

**On Windows:** install [Git for Windows](https://git-scm.com/downloads/win), so Claude Code runs these scripts in Git Bash. Where a command here says `python3` and your PC has only `python`, use `python`. In WSL, follow the Linux steps.

Each subdirectory here is a self-contained skill. Copy or symlink the skill directories into your `~/.claude/skills/` so Claude Code picks them up:

```bash
mkdir -p ~/.claude/skills
cp -R claude-maintenance-skills/project-status \
      claude-maintenance-skills/split-claude-md \
      claude-maintenance-skills/salvage-session-archives \
      claude-maintenance-skills/clean-sessions \
      claude-maintenance-skills/save-script-to-skill \
      claude-maintenance-skills/improve-dev-workflow \
      claude-maintenance-skills/compare-skills \
      claude-maintenance-skills/model-fit-review \
      ~/.claude/skills/
```

To use the hooks, copy them into `~/.claude/hooks/` and wire them in `~/.claude/settings.json`. The session-idle guard runs on two events; the clean-sessions hook runs at start-up in the background (`"async": true`), so it never delays your first prompt, and it needs the `clean-sessions` skill installed:

```bash
mkdir -p ~/.claude/hooks
cp claude-maintenance-skills/hooks/session-idle-guard.py \
   claude-maintenance-skills/hooks/clean-sessions-start.py \
   claude-maintenance-skills/hooks/_session_entrypoint.py \
   ~/.claude/hooks/
```

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [
          { "type": "command", "command": "python3 \"$HOME/.claude/hooks/clean-sessions-start.py\"", "async": true }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          { "type": "command", "command": "python3 \"$HOME/.claude/hooks/session-idle-guard.py\"" }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          { "type": "command", "command": "python3 \"$HOME/.claude/hooks/session-idle-guard.py\"" }
        ]
      }
    ]
  }
}
```

The hooks need `python3` (3.9+) and nothing else. The saves the session-idle guard asks for use the `save-context` and `close-session` skills from the multi-phase-skills-framework pack, and the fresh-session step uses the `new-session` command from the claude-commands pack.

## Assumptions

These skills assume the standard Claude Code layout: a per-project data directory at `~/.claude/projects/<X>/` holding an optional `CLAUDE.md` and a `memory/` folder, and the dash-encoded transcript "leftover folders" Claude Code creates under `~/.claude/projects/`. All paths derive from `$HOME`, so the skills work on any machine without editing. `project-status` also reads a repo-root `CLAUDE.md` when one exists.

`clean-sessions` reads the session list with `claude agents --json --all` and removes a session only with `claude rm`, so it needs a Claude Code version with the agent view. It files a session under its own project only when that project has a folder you made at `~/.claude/projects/<X>/` (not one of the dash-named transcript folders Claude Code makes) and the session's working directory is inside it, or inside a code repository `<X>` in the `PycharmProjects` folder of your home directory, which maps to the project folder named `<X>` or `Python-Project-<X>` (change `REPOS_DIR` near the top of `clean-sessions/scripts/clean_sessions.py` if your repositories live elsewhere). Every other session goes to one cross-project `TODO.md`, in the transcript folder Claude Code uses for your home directory; the script creates that folder the first time it writes there. Its messages say "the user"; change `DECIDER` in the same script, and `PERSON` in the hook, to your own name if you prefer.

## Optional integrations (not bundled)

`project-status` checks several things when the tool or file is present and skips them silently otherwise. None are required:

- `git` and the GitHub CLI (`gh`) for branch state and open PRs.
- A deploy host (for example Render) and local Docker, for deploy and container health.
- OpenSpec for change-progress tracking; it is a separately installed tool (`npm install -g @fission-ai/openspec`) and `project-status` will suggest `/opsx:apply` only when an OpenSpec change with open tasks exists.
- A `COMMENTS.md` review file, read for unresolved blockers when one is present.

The `improve-dev-workflow` efficiency pass needs `python3` and nothing else. It also runs `save-script-to-skill/scripts/find_session_scripts.py` from this pack, and reads the session-recovery step of `save-context` from the multi-phase-skills-framework pack. Run `python3 improve-dev-workflow/scripts/test_session_facts.py` to check the counting script.

`compare-skills` uses the GitHub CLI (`gh`) to fetch a skill from GitHub. Its optional Google Sheet needs `google-api-python-client` and `google-auth-oauthlib`, a desktop OAuth client from your own Google Cloud project with the Sheets API switched on, and a one-time sign-in with `compare-skills/scripts/mint_sheets_token.py`. The markdown table needs none of these.

`model-fit-review` needs a Python with PyYAML (`pip install pyyaml`), `curl`, and network access to the Claude Code documentation and the Anthropic, OpenAI and Google pages listed in `model-fit-review/reference/lab-sources.txt`. `model-fit-review/scripts/model_watch.py check` reads the model lists named in `reference/model-lists.txt` with `curl` (no model call) and prints `NEW <lab> <id>` when a lab lists a model it has not seen, so you know when to run the review again. A run reads every file with parallel helper agents, about 2M tokens for seven readers over 1.5 MB, so it is a once-per-model-family job.

The session-lifecycle skills that pair naturally with these (`save-context`, `close-session`, `todo`) live in the separate multi-phase-skills-framework pack, and the `new-session` command lives in the claude-commands pack, so they are not duplicated here. The `save-context` step 7 is what calls `improve-dev-workflow` at the end of a session, and its `rules/improve-dev-workflow.md` is the standing rule for when to run it mid-session. `close-session` counts old background sessions with the `clean-sessions` script and points to the skill, and `clean-sessions` writes its entries in the `todo` skill's `TODO.md` format. For a project you are done with, the order is `close-session`, then `clean-sessions`, then `salvage-session-archives`.

## Conventions

- `project-status` and `salvage-session-archives` (before its final confirmed deletion) are read-only orientation passes. `split-claude-md` restructures `CLAUDE.md` locally and does not commit or push.
- `clean-sessions` removes a session only after its TODO entry is written and read back from disk, or, for a Done session Claude found nothing worth keeping in, after the reason is written to its log. It never passes `--discard-unpushed` or `--force-remove-worktree` to `claude rm`, so a session whose worktree holds unpushed work stays, and you decide about it.
- Writing follows plain-prose conventions: no em dashes, no marketing adjectives, no Unicode box-drawing characters in tables.

## Credits

`improve-dev-workflow/reference/agent-writing-checklist.md` is written in my own words from the ideas in the `writing-for-agents` skill by Matt Pocock ([mattpocock/skills](https://github.com/mattpocock/skills), MIT).

## License

MIT. See [LICENSE](LICENSE).

## Model routing

The skills in this pack pin a Claude Code model alias in their frontmatter, so each artifact runs on the tier its work needs:

- `model: inherit`: planning and judgment-heavy review. These run on your session model, so start a planning or review session on your strongest model (switch with `/model`).
- `model: opus`: execution and content work
- `model: sonnet`: routine or mechanical steps

If a pinned model is not available on your plan, or you prefer different routing, edit the `model:` line in the artifact's frontmatter, or delete it to inherit your session model.
