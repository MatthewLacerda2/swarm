---
name: issue-batch
description: Run a set of issues from the board to merged. Covers how many agents and branches run at once, which ones can safely run together, worktrees, briefing coders, re-reading the board, and turning lessons into changes. Each branch's own path to merged is `ci-merge`. Use when starting work on one or more issues, when deciding what to start next, or when told to "do the issues".
---

# Working a batch of issues

The user rarely has one issue. An idea becomes several, and more appear once coding
starts. This is how a set of them gets worked without the batch costing more than the
work.

## Who does what

- **The batch's session decides, briefs, reviews, labels and reports.** It reads every
  diff, dispatches the independent reviews, labels what is ready, and keeps the board
  moving. It writes no large change itself: a session holding the whole batch in its
  context is the most expensive place to write code.
- **Coders are subagents**, one per branch, each in its own worktree.
- **Independent reviewers are subagents** too (`independent-review`).
- **Each kind of work has its model**, unless the user says otherwise. Coders and
  reviewers run on Opus (`model: "opus"` on the Agent tool). An agent that only
  resolves a conflict the queue handed back, or runs steps with nothing to decide (a
  rebase, a wait on CI, a merge by hand), runs on Sonnet (`model: "sonnet"`). The
  batch's session keeps what needs the whole picture: the plan, the briefs, the issues
  it files, the answer to a finding, and the prose of `CLAUDE.md` and the skills. A
  coder whose change makes those untrue lists what they must now say; the session
  writes it.

## How many agents at once

- **At most five agents write code at once**, cloud and local together. More buy
  conflicts and rebases, and the queue drains them no faster.
- Independent reviewers do not count, and neither do agents that only read and
  think (research, review, planning): they need no worktree.
- A coder answering its review's findings is writing code, and counts. Review rounds
  stack on top of new work, so start the next coder only once the answering ones are
  back under five.
- The batch's session is one more, always.

**The machine is the second limit.** Every coder runs `make check`, and its tests start
real sandboxes for about 100 seconds on 8 cores that every worktree shares (*What a
worktree does not isolate*, below). Five suites at once is slow, not wrong; a test
that times out or a sandbox killed while other suites ran is the machine, not the
branch (`ci-merge`, *Before marking it ready*).

Inside those limits, file collision is the finer one.

## The merge queue does the waiting; collision is the limit

Merging by hand costs the waiting, not the runner: whoever merges watches CI, rebases,
waits again, merges and deletes the branch, holding their whole context open the
entire time, once per pull request. A fast CI does not make that free. So the batch's
session never sits through CI: it reads the diff, labels the pull request `queue` once
it is reviewed and ready, and keeps one watch running in the background for the whole
batch (`ci-merge`, *Feeding the merge queue*). The queue hands back only what needs
somebody.

What the queue cannot drain is the collision between branches. Over shared files, N
branches cost **N(N-1)/2 rebases**. That is git's bill, not the runner's: the queue does
a clean rebase in seconds, but hands a colliding one back, and that one is a session.
**Cap the number of branches in flight on file collision**, not on CI, and not on a
person's reading time, because nobody reads the diffs (`CLAUDE.md`, *Pull Requests*).

## One suite: shared surfaces serialize

Every branch that changes Python is judged by the same `pytest` suite (`make test`),
and CI runs it whenever a change touches what the tests read (`tools/ci_paths.py` holds
the list; a change to Markdown alone skips it). So any two such branches can break each
other:

- One branch renames a function in `taskswarm/store.py`, another adds a caller of the
  old name. Each is green alone; together the suite fails.
- One branch changes what a tool returns, another adds a test in `tests/` that reads
  the old shape. Same failure.

The queue does not re-verify a branch that merges cleanly: it merges it as it is, and
`main`'s own run of the merge is what catches the pair. A red `main` then holds every
other merge until the fix lands (`ci-merge`, *Feeding the merge queue*), so the damage
is one fix branch, not a broken batch. When two branches touch the same shared surface
(a function both call, the store's format, a prompt both edit, a `RunConfig` field
both read), skip even that: **label the second only once it is rebased onto the `main`
the first landed in**, so its own run re-verifies the pair. Branches whose diffs share
no surface need nothing.

**Keep a rule and its enforcement on one branch.** What agents are told and what the
code enforces must say the same thing (`CLAUDE.md`, *Rules*: every number an agent is
told comes from `RunConfig` and is the one the code enforces). A sentence in
`taskswarm/prompts/system.md` on one branch and its check in a handler on another can
both be green while a run tells agents something untrue.

## The files where everything collides

The ones every feature appends to. Two branches landing in the same one at the same
time is the case to avoid:

- **The `Makefile`, `CLAUDE.md`, `README.md`, `.github/workflows/ci.yml` and
  `tools/ci_paths.py`**: every new gate or tool is a target, a line in the gates, a
  sentence in the docs, and often a path. Every new top-level file or folder must be
  placed in `tools/ci_paths.py` (its test fails until it is) and, when docs name paths
  in it, in `ROOTS` in `tools/docs_lint/named_paths.py`. Infrastructure branches collide
  here more than features collide anywhere: each merge sends the other open ones back
  to rebase. Run infrastructure branches that add a target one or two at a time.
- **`tools/review_triggers.py`**: a file split or added in a guarded area adds its
  paths to a trigger, and the `independent-review` skill's *When* names them too.
- **`taskswarm/prompts/system.md`**: most behaviour changes add a sentence that agents
  are told.
- **`taskswarm/tools.py` and `taskswarm/handlers.py`**: every new tool is a definition
  in `TOOLS`, a line in `ALLOWED` for the roles that get it, and a handler in
  `_HANDLERS`.
- **`taskswarm/config.py`**: every new number is a `RunConfig` field.
- **`taskswarm/db.py`**: every new column is a line in `SCHEMA` and a line in the
  upgrade in `DB.__init__` that adds it to a run saved before, so that run still opens.
  A merge that keeps one and drops the other breaks resuming an old run, which no test
  of a fresh run shows.
- **`taskswarm/readme.py`**: anything new a run leaves in its folder gets a line in the
  run's `README.md`.
- **`tests/conftest.py`**: the scripted model and every shared fixture.
- **`pyproject.toml` and `uv.lock`**: never hand-merge the lock. Take one side whole and
  run `uv lock`.

**Before starting a second branch, ask whether it lands in any of these.** Three
branches in `connectors/`, `taskswarm/channels.py` and a workflow file barely touch each
other. Two branches both adding a tool, or both adding a sentence agents are told,
collide by construction.

## Group the work before splitting it

**Split by responsibility, not by parallelism.** If a parent's sub-issues all land in
the same file, they are **one branch**, not one each.

Splitting an issue so several agents can run at once optimises the half that was never
scarce, and manufactures collisions: four sub-issues each adding a tool is four edits
to `taskswarm/tools.py`, four rebases and four reviews for one coherent change.
Sub-issues are for work that is genuinely separable in the code, not for work that is
merely listable.

A small change need not be a branch. It may ride along in whichever pull request is
already standing in that file.

## One worktree per branch

`CLAUDE.md` (*Working agreement*) asks for it. Each worktree lives inside the clone,
under `.claude/worktrees/<name>`, which `.gitignore` leaves out and where
`make claude-usage` looks for a worktree's sessions. Each needs `uv sync` once: it gets
its own `.venv`, built from its own branch's `uv.lock`, so a branch that bumps a
dependency never changes what another branch's tests run on. Two branches taking turns
in one checkout share that `.venv` and its files on disk, and `make test` judges
whatever is on disk.

What a worktree does **not** isolate:

- **The sandboxes' slice.** Every sandbox on the machine runs in one user unit,
  `task-swarm.slice`, installed once from `deploy/task-swarm.slice` into
  `~/.config/systemd/user/`. Its memory, CPU and task limits are for all sandboxes
  together, so several worktrees' suites share them. A branch that edits
  `deploy/task-swarm.slice` changes nothing on the machine until someone installs the
  file again.
- **The machine's cores and memory**: 8 cores, shared by every suite and every agent.
- **What lives under the home folder.** The API key under `~/.config/task-swarm`, the
  runs folder under `~/.local/share/task-swarm/runs/`, uv's cache. The tests use
  neither the key nor the runs folder (the model is scripted and each test's run lives
  in a temporary folder), which is why parallel suites are safe. A real run is the
  user's to start (*When to hand back*).
- **What is gitignored in the main checkout.** A new worktree does not have
  `taskswarm/config.local.toml` or `smoke-log.local.md`: they stay in the main
  checkout. A coder changing how agents are prompted or scheduled reads the log there
  (`CLAUDE.md`, *Rules*).
- **The repository config.** Every worktree reads the same `.git/config`, so a
  `git config` run in one (`make setup`'s hook path included) changes it for all of
  them and for the main checkout. A worktree on a branch older than `.githooks/` runs
  no hook at all.

**Remove a worktree the moment its branch merges.** The queue does it after a merge,
unless the worktree is locked or holds work `main` lacks: a commit, a change, or a file
git ignores and cannot give back (a `smoke-log.local.md` copied in, a run folder). What
`uv sync` or a gate writes again (`.venv` and the caches) does not keep it.

## Starting

- Assign the user the moment work actually begins, and tell them. No assignee means
  free to take. **Unassign** if it turns out the issue was never started.
- Worktree off the latest `main`, on a branch named for its issue
  (`<prefix>/<N>-<what>`, the prefix by its type), pushed under the same name. The queue
  reads a branch named `N-...` or `<prefix>/N-...` as issue N's own, and refuses to
  merge it unless its description closes N or names it with `refs #N`.
- Run `uv sync` in the worktree. The pre-commit hook is `make setup`, once per clone,
  never per worktree: it writes the config every worktree shares, so a coder never
  runs it.
- The pull request says `Closes #N` for the issue it closes, with the number checked,
  is assigned to the user, and is opened as a **draft** on the first push (`ci-merge`,
  *What a ready pull request claims*).

## The path to merged

Each branch takes the `ci-merge` path, the same as outside a batch. What the batch
changes:

- **Starting the batch was the approval**, so each pull request merges the moment
  `ci-merge` clears it, without asking.
- **The batch's session reviews and labels; the queue merges; the coder does
  neither.** The session dispatches `independent-review` when a trigger hits, sends the
  findings back to the coder to answer, and labels the pull request `queue` once it is
  ready. A hand-back goes to the coder that wrote the branch.

## Re-read the board after every merge

A merge changes the graph. Whatever the merged issue blocked is fair game the moment it
lands, so the decision is one merge wide, not one batch wide.

Re-reading is not a licence to start everything. The ceiling is five coders and the
collision list above, and an unblocked issue left unstarted is not wasted capacity: it
is a rebase not yet paid for. Priority (`infrastructure`, `architecture`, `fix`,
`foundation`, `feat`; `documentation` any time) orders what gets **merged**, not what
gets started.

**A stage label is the only absolute stop.** `planning` and `human` mean not yet, and
no amount of the issue looking ready overrides that. Everything else is startable the
moment it exists, including an issue filed a minute ago.

## Briefing a subagent

Point it at `CLAUDE.md`, then `README.md` (*Working on task-swarm* has the gates), then
the issue, which is written to be read cold (`CLAUDE.md`, *Issues*). Brief the result to
reach and how it is checked, never the steps: whoever holds a task decides how to do
it. Beyond that:

- Name the **base commit** and what has landed recently that it must respect, and have
  it `git fetch origin` right before it reports that `origin/main` has not moved: in a
  busy batch, it has.
- Name the **siblings** and which files they are touching.
- Start it with a **description that names its issue** (`#<n> <what it does>`):
  `make claude-usage` ties an agent's tokens to a pull request by that number.
- Tell it which gates to run: `make lint` and `make test` while working (`make fix`
  repairs what ruff can), `make check` before the pull request goes ready. Point it at
  `ci-merge` for the rest.
- Tell it **not** to merge or label `queue`: merging belongs to the queue the batch's
  session feeds.
- Tell it **not** to review its own pull request. When a trigger hits, the batch's
  session runs `independent-review` and sends the findings back to the coder
  (`SendMessage` resumes it with its context) to answer.
- Tell it **never to spend money**: `task-swarm run`, `task-swarm resume` and
  `make live-check` call the real API, and each is asked of the user first, every time,
  through the batch's session. No test needs them. A check only a real run can give
  goes under `## For a human` in the pull request.
- Tell it not to run `make setup` or `make labels`: both change what every worktree and
  every issue share.
- **Scratch filenames must carry the issue number.** The scratchpad is shared between
  sibling agents, and a collision swaps one pull request's description for another's.

## When to hand back to the user

- About three attempts at the same failure.
- **A decision that is genuinely theirs.** The reader is a developer, so hand back the
  engineering call rather than a simplified version of it: name the options and what
  each costs. The ones that are always theirs (`CLAUDE.md`, *Take the initiative*):
  what agents are told (the system prompt, a tool's description, a message), what a
  gate refuses, the format of the store or of a run folder, how the folder of a
  finished run is read, what the sandbox allows, a default in `RunConfig`, and a rule
  in `CLAUDE.md`. A check for a rule already written down is not on this list, and
  neither is making a description true.
- **Anything that spends their money**: a real run, asked every time.
- The mechanics, per `CLAUDE.md`: push what you have, leave the pull request **draft**,
  comment the bottleneck, tag the user, and stop. Do not thrash.

Working unattended, a question that only blocks one issue is a comment on that issue
and a move to the next, not a night spent idling. A question that blocks the batch is a
hand-back.

**Everything else is decided, written down, and not waited on.** A call the issue left
open, and that is not on the list above, takes the default that the issue, `CLAUDE.md`
or the code's own conventions point to; the pull request says what was chosen and why.
**A human check is never a hold either.** Some proof only a person can give: a real run
against the API, which spends money, or reading what a run left in its folder. Agents
do not start real runs, so put the check in the pull request as a `- [ ]` item under
`## For a human` for the user to run later, and carry on. If it turns out broken, that
is a bug to file and fix, not a reason the batch waited.

## Learn from the batch: every lesson ends as a change

A batch finds the traps, gaps and bugs in the tooling faster than anything else. A
lesson that only reaches the chat is lost, because the next session starts without it,
and one kept in Claude's local memory reaches only this developer's sessions
(`CLAUDE.md`, *Working agreement*: memory is the developer's). So every lesson ends as
exactly one of:

- **fixed**: a pull request that removes the cause;
- **enforced**: a lint rule, gate or test that makes it impossible to repeat, the first
  choice whenever a machine can tell (`CLAUDE.md`, *Working agreement*: a convention a
  machine can check is a gate);
- **documented**: this skill or `CLAUDE.md`, for what the repository cannot change and
  no check can hold (a platform behaviour, a procedure);
- **tracked**: an issue with the evidence (run ids, pull request numbers, the failing
  output) and a proposed fix, never just the symptom.

A note with no signal (it has not bitten, will not, and costs nothing left alone) is not
a lesson, and is dropped (`CLAUDE.md`, *Issues*: file an issue only on a signal).

**Mid-batch, fix what blocks or bites twice.** When a lesson costs the running batch
time (a gate that misleads, a brief that makes every agent re-solve the same trap), fix
it now. It is infrastructure, so it outranks whatever was next. Correcting a stale
description (a skill, `CLAUDE.md`, a README) is part of that and needs no one's
approval; changing a **rule** is changing a decision, which needs the user's approval,
so it is filed with `planning` and raised at the next check-in.

**Otherwise, file it and keep going.** File an agent's "follow-up, not in this pull
request" notes and a pull request's open decisions the moment you read them, not at the
end: each one that carries a signal; the rest are dropped. Every issue you file on your
own carries `agent`.

**At the end, run a retro before reporting back:**

1. List every trap, gap, surprise, workaround and hand-back from the batch: your own
   notes, each pull request's decisions, the issues the agents filed. Ask the question
   the user would otherwise have to: what would have made this batch faster, or less
   work? Each answer is a lesson like the rest.
2. Map each one to fixed, enforced, documented or tracked. Anything unmapped that
   carries a signal gets an issue now.
3. **Refresh the unstarted issues whose ground moved.** Add a short *Context update*
   comment to the issues next in line: what merged that they build on, and what changed
   under them. Re-scope or close any the batch made moot. Never touch a `planning`
   issue's scope.
4. Put the mapping in the report, so the user sees each lesson turned into a change
   rather than only described.

## Reporting back

The user is not reading the transcript of a batch. Batches take long, often hours,
usually overnight, and the transcript is, if anything, notes for Claude itself.

**The report opens with what is left for the user to do.** `make checks SINCE=<start>`
(the batch's start, in UTC) prints every human check still unticked in what merged,
ready to paste, then the open issues carrying both `planning` and `human`, put to the
user as a question: which label stays. Then the real runs the batch asked for, if any.

**When things go well, say what the result was.** When things did not go as one would
expect, say what the surprise was. That does not mean things went badly; it is written
down because the more we can predict, the better we improve. Include the retro's lesson
to change mapping.

Two things still interrupt, because they are the ones the user would want to overrule,
and overruling is only possible while the batch is still running: **a change to the
user's own files** outside the repository, and **a decision reversed**, where the issue
said one thing and the branch did another.
