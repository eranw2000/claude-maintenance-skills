2. **Write the entry to a file**, for example `/tmp/clean-sessions-<id>.md`. Shape for a
   Needs-input session:

   ```markdown
   - [ ] **Answer the questions session "<name>" (<id>) was waiting on; idle since <YYYY-MM-DD>, taken off the agent list <today>.** It was working on: <one line from intent>. Restart: `cd <cwd> && claude`, then say "<the first sentence that restarts the work>".
     - Q1: <question> Options: <label> / <label> / <label> (the session recommended <label>)
     - Q2: ...
   ```

   Shape for a Stopped session:

   ```markdown
   - [ ] **Pick up session "<name>" (<id>), stopped; idle since <YYYY-MM-DD>, taken off the agent list <today>.** It was working on: <one line>. It stopped at: <one line>. Restart: `cd <cwd> && claude`, then <the first command or sentence>.
     - Next: <concrete action 1>
     - Next: <concrete action 2>
     - It was asking: <question> Options: <label> / <label>
   ```

   Shape for a Done session with work left (`work_left` is set). Read the whole last message
   and name only the work that is really unfinished ("push the branch, then the review"), not the
   "Pick what's next" suggestions of a finished run:

   ```markdown
   - [ ] **Finish what session "<name>" (<id>) left; done since <YYYY-MM-DD>, taken off the agent list <today>.** It was working on: <one line>. Left to do: <one line>. Restart: `cd <cwd> && claude`, then say "<the first sentence>".
     - Next: <concrete action 1>
     - Next: <concrete action 2>
   ```

   **First check whether the follow-up is already in the target TODO.md** (most sessions write
   their next step into the "start here" pin before they end). When it is, do not add a copy:
   quote a distinctive piece of it, at least 12 characters, exactly as the file has it, and use
   `--already-in-todo` in sub-step 3 instead of `--entry-file`. The script checks the file holds
   that text before it removes anything, and it cannot check that the text covers the follow-up:
   quote the item that does. A session can leave several things, so check each one.

   **A search that finds nothing does not prove the item is missing, and one that finds a word
   does not prove it is there.** Search without regard to case and with more than one wording
   ("Invoice" does not find "invoice" or "bill"), and read the line you found. For a fact or a decision, also look
   in the project's CLAUDE.md and memory, since that is where those are saved. When a fact is
   safe there, name that file in the report; `--already-in-todo` still needs a TODO line, so
   write a short entry pointing at it if the TODO has none.

   A fact or decision worth keeping goes in the entry as a sub-bullet starting `- Keep:`.

   Rules for the entry: the first line starts with `- [ ] ` and names the session id; every
   further line is a sub-bullet indented two spaces; no blank line inside; no em dash; no
   box-drawing characters; plain words a colleague who was not there can act on (no hook, gate,
   verdict or skill names, no phase numbers); do NOT offer `claude attach <id>`, since the
   session is about to be removed; give enough context to restart the work instead. Keep it to
   what the next session needs, not a retelling of the session. The script rejects an entry
   that breaks the shape and removes nothing.
