---
name: independent-review
description: Get an unbiased review of a pull request before it merges, from a fresh, read-only reviewer that never saw the coder's reasoning, then answer the findings on the pull request. Use before merging a pull request that touches the sandbox or file safety, the gates on the plan or the store, the schedule or the money, what agents are told, CI or the gates, or is a refactor; and whenever the user asks for a pull request (open or already merged) to be reviewed. Batch or not.
---

# Independent review

## Why it exists

Nobody reads the code line by line (`CLAUDE.md`, *Pull Requests*), so besides the gates
a pull request gets exactly one read: this one. A coder reviewing its own diff reviews
what it meant to write, not what it wrote. The gates catch what a machine can state;
they cannot tell you that a new mount puts the user's home inside a sandbox, that a
sentence agents are told no longer matches what the code enforces, or that a run saved
yesterday no longer resumes. So a pull request that touches what the gates cannot see
gets one more read, by an agent that reads it the way an outsider would and is never
told what to think of it. **Everything below exists to keep the coder's bias out of the
reviewer.**

The review itself is Claude Code's built-in `code-review` skill. It ships with Claude
Code and is updated whenever the model changes, so this skill only says **when** to run
it, **how to dispatch it without bias**, and **what to do with what it finds**. It never
restates how to review: that part would go stale here and stay current there.

## When

Before the merge, when the pull request hits any **trigger**:

- **The sandbox and file safety**: `taskswarm/sandbox.py`, `taskswarm/confinement.py`,
  `taskswarm/terminal.py`, `taskswarm/safeio.py`, `tests/test_sandbox_escape.py`, the
  agents' commands in `agent_bin/`, and the sandboxes' slice in `deploy/`.
- **The gates on the plan and the store**: `taskswarm/plan.py`, `taskswarm/store.py`
  with `taskswarm/observations.py`, `taskswarm/corrections.py`,
  `taskswarm/derivations.py`, `taskswarm/personal.py` and `taskswarm/copies.py`, `taskswarm/schema.py`,
  the tools that enforce who may do what
  (`taskswarm/handlers.py`, `taskswarm/hand_in.py`, `taskswarm/store_tools.py`), and
  `taskswarm/channels.py`, which keeps a post from waking anyone or changing a task.
- **The schedule and the money**: `taskswarm/orchestrator.py`, `taskswarm/agent.py`
  (the calls limit and the reservation before each call), `taskswarm/task_job.py`,
  `taskswarm/final_review.py`, `taskswarm/progress.py`, `taskswarm/run.py`,
  `taskswarm/config.py`, `taskswarm/llm.py`, `taskswarm/searches.py`, and
  `taskswarm/db.py`, which holds what a killed run resumes from.
- **What agents are told**: `taskswarm/prompts/`, `taskswarm/prompts.py`,
  `taskswarm/assignments.py`, `taskswarm/planner.py`, `taskswarm/tools.py`,
  `taskswarm/library.py`, which
  writes the head of a data library's list of tables that agents read, and
  `taskswarm/library_write.py`, which writes it and keeps it from changing under a run
  that can resume, and `taskswarm/library_draft.py`, which drafts a table's card.
- **CI and the gates**: `.github/`, the `Makefile`, `tools/`, `.githooks/`,
  `pyproject.toml`, `uv.lock` and `.python-version`; and what Claude Code itself enforces
  here, `.claude/settings.json` (what may run unasked) and `.claude/hooks/` (what runs
  after every edit). `pyproject.toml` counts on a branch only when something outside its
  lists of dependencies changes, or a dependency is added to a list or moved to another:
  a version changed or a dependency removed is no trigger (`gated` in
  `tools/review_triggers.py`). `uv.lock` counts only when a package the project names
  (its dependencies, extras and groups) resolves to a first version number the base did not, 0.x
  included (`lock_gated`); a package it does not name never counts. `.github/` counts whatever
  changes, a new version of an action included: it is new code running in CI.
- **A refactor**: the `refactor` label, on the pull request or on an issue it closes,
  or more than 1,000 lines added.

The paths each trigger covers are listed once, in `tools/review_triggers.py`: the merge
queue reads it to hold a triggered pull request until its review record exists, and
`make tools` fails while a path named above is missing from it. A file split into
several adds its new paths to the trigger of the file it came from, there and here, so
what the review guarded stays guarded. Ask it about the branch checked out with
`python3.14 -m tools.review_triggers`, after a `git fetch origin main`: it names the
triggers hit and the review's level. Another commit is named after it, by its sha or
as `FETCH_HEAD` after a fetch of its own, made last (`git fetch origin pull/<n>/head`):
one fetch of two refs leaves `FETCH_HEAD` on the first. For paths not written yet, an
issue's plan, `--paths <path>...` answers by path alone.

The list is the floor, not the whole of it. Code moved between files in a small diff,
or a gate that starts reading a file not listed, is for the session that labels the
pull request to catch while reading the diff.

And **on demand**: whenever the user asks for a pull request to be reviewed, open or
already merged (*Catching up on a merged pull request*, below).

## Dispatch

- **The `reviewer` agent**: the Agent tool with `subagent_type: "reviewer"`
  (`.claude/agents/reviewer.md`). **Never `"fork"`**: a fork inherits the coder's whole
  context, and with it the bias this skill exists to avoid. Its definition holds what
  every review shares, so the prompt does not repeat it: it has no tool that edits or
  writes a file, it works in a detached worktree of its own and may run a gate there,
  it probes in the scratchpad, it never calls the real API, and it writes nothing to
  GitHub. It still has a shell, so all but the first are its instructions, not a lock.
  In a session older than the definition, dispatch `general-purpose` with
  `model: "opus"` and `isolation: "worktree"`, and point it at that file: without its
  own worktree it would check the pull request out in the checkout everyone shares.
- **Its description names the pull request** (`Independent review of PR #<n>`), so
  `make claude-usage` can tie the review's tokens to it.
- **Its level is the trigger tool's** (`level:` in its answer), and `high` when it
  names none (no trigger hit, or a merged pull request, which it cannot judge): pass it
  as the Agent tool's `effort` and as the `code-review` level in the prompt. The model
  stays Opus, unless the user says otherwise: this read is the only one the code gets.
- **The prompt carries only what an outsider would get:** the pull request number, the
  issue it closes, the steering for the pull request's nature, and the template below.
  **Not** a summary of the change, the coder's rationale, what was already checked,
  which differences are "known and fine", or what you expect it to find. The
  description is fair game, since it is what the author tells every reader, and the
  reviewer tests its claims rather than trusting them.
- **One reviewer per pull request**, all dispatched in the same message when there are
  several. A stacked pull request is reviewed on its own diff (`gh pr diff` compares
  against its base); say so in the prompt, so the reviewer does not report the base's
  code as this pull request's.

### Prompt template

```
Review PR #<n> of this repository. <If stacked: "Its base is PR #<m>; review
only this PR's own diff.">
It closes issue #<i>: read it with `gh issue view <i>`; it is what the PR is
meant to deliver. <Or: "It closes no issue; its description says what it is
for.">

Run the `code-review` skill on the PR at `<level>`, without `--comment` and
without `--fix`.

Look especially for: <the steering list for each trigger the PR hits, pasted
whole>.

End the report with its verdict, on a line of its own: `Verdict: blocks` or
`Verdict: does not block`.
```

### Steering, by trigger

Paste every list whose trigger the pull request hits.

- **The sandbox and file safety**: an agent still cannot read or write outside its own
  folder and the read-only mounts; the user's home and other drives are still not
  mounted; a path an agent gave is read through `safeio`, never opened directly; the
  network rules still hold (the local network blocked, the search port leading to the
  run's gate); a change to what a sandbox is given or allowed comes with an escape test
  that fails without it; no check was loosened to make a test pass.
- **The gates on the plan and the store**: a gate still refuses what it refused, and its
  message says what is wrong and what to do; a change is applied whole or not at all;
  who may change a record still follows who owns the task that wrote it; a plan the
  user gives passes the same gates as one an agent sets; a correction passes the same
  gates as a first write; what a finished run left on disk still reads.
- **The schedule and the money**: every model call reserves its worst-case cost before
  it is made; the budget, the hard stop and each agent's caps are enforced with the
  numbers agents are told, and those come from `RunConfig`; a call's worst case fits
  what is left of its agent's budget and of its task's; no one hands work to a
  stronger model than its own; state is written before the next step, so a killed run
  resumes; no search goes around the count; a limit is announced before it stops
  anyone, and the budget is never told to a reviewer.
- **What agents are told**: the system prompt and the tool definitions stay identical
  for every agent of a run, with role text only in the first message; every number an
  agent is told is the one the code enforces; every limit that affects an agent is told
  to it; no figure is given as a target; a conversation stays append-only; whether a
  run saved before the change still resumes, and if not, that the pull request says so.
- **CI and the gates**: a red gate still fails its job, and `CI ok` still `needs:` every
  job; the triggers still fire (drafts, `ready_for_review`, pushes to `main`, the
  nightly); `make` locally and Actions run the same target; a lint rule still catches
  what it claims, and its own tests say so; caching cannot hide a failure; permissions
  and secrets are minimal, and no paid API call or secret reaches CI; what the workflow
  does to the runner so sandboxes start does not make an escape test pass that would
  fail on a normal host; a file a test reads is in the path list that decides whether
  the tests run.
- **A refactor**: the same output for the same input; callers left on the old path;
  moved code still tested; dead code left behind; scope beyond the refactor; what
  agents are sent unchanged byte for byte.

## Answering the findings

The coder answers: resumed with `SendMessage` when it is a subagent, or this session
when it wrote the pull request. Relay each finding whole (the place, the defect, the
scenario), never a one-line label the coder has to ask about. The relay adds no scope
of its own: before asking for more than the finding, re-read what the issue leaves
out, since an owner's "port only the core" outranks a reviewer's idea. The reviewer can
be wrong, so every finding is checked against the code first. Then:

1. **Must-fix** findings are fixed on the pull request's branch. Anything declined gets
   its reason. A finding that needs a decision that is genuinely the user's
   (`CLAUDE.md`, *Take the initiative*) goes to them, and the pull request stays a
   draft that names it.
2. The gates are re-run (`make check`) and the branch pushed. In a stack, the pull
   requests above are rebased onto the fix.
3. **One pull request comment, headed `Independent review`**, lists every finding and
   what became of it: fixed (with the commit), declined (with why), or sent to the
   user. Say so if there were no findings, too. Since no person reads the code, this
   comment is the record that the review happened. The heading is the comment's first
   line, alone or with a short note in parentheses
   (`## Independent review (second round)`), and the next line names the head the
   findings were answered on, in full: `Reviewed head: <the branch's full sha after
   step 2's push>`. The merge queue counts the record for that head only, or for a
   rebase of it that resolved nothing (its tree is exactly the reviewed change replayed
   onto the new base); anything else pushed after it owes a review of the new commits
   and a new record naming the new head. The line right under `Reviewed head:` is the
   last round's verdict, copied from the last line of its report: `Verdict: blocks` or
   `Verdict: does not block`. A report that ends with none still had an outcome:
   `blocks` when the round found something to fix before the merge. Earlier rounds'
   verdicts go further down, with their rounds. The queue reads only that line and
   takes either value: whether a `blocks` owes another round is step 4's. Post it from
   the pull request's author or an assignee: nobody else's counts.
4. **The verdict decides whether there is another round.** `does not block`: whatever
   is worth taking is fixed, pushed and recorded, and the review is over. `blocks`: the
   must-fix findings are fixed, and when the answer added logic (it reworks a gate,
   what agents are told, or the code substantially) one more reviewer reads it;
   otherwise one round is the review. When two rounds have each found a hole in the
   same mechanism, the third replaces the mechanism rather than patching it again. A
   new defect is most often in the code an answer added, so the next reviewer is given
   only the answer's commits (the template's first line names them, and how to read
   them), and the relay that precedes it says so: the coder keeps the answer in commits
   of its own, pushes and stops there, and the record and ready wait for the last
   round. The record then lists every round.

Then the pull request carries on along `ci-merge` to merged. The review runs alongside
the gates and CI; it never replaces them.

## Catching up on a merged pull request

Same dispatch, on the merged pull request's number. Its fixes go in a **new pull
request** off `main`, whose description names the reviewed one; the
`Independent review` comment goes on the reviewed pull request and links the fix.

## Common mistakes

- Dispatching a `fork`. That is the coder again, with the coder's blind spots.
- Briefing the reviewer with the coder's summary "to save it time". It then reviews the
  summary, not the code.
- Letting the reviewer push its own fixes. It reports; the coder fixes.
- Merging a triggered pull request before its `Independent review` comment exists.
- Posting the record before the fixes are pushed. It then names a head that is no
  longer the branch's, and the queue hands the pull request back.
- Waiting for a person to review the code after this one. Nobody will; this review and
  the gates are what the pull request gets.
- Skipping the review because the diff is small. The trigger is what the change
  touches: a ten-line change to what a sandbox mounts is reviewed; a 300-line new
  connector in `connectors/` is not.
