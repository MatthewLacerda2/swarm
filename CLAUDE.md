# CLAUDE.md

**task-swarm** runs a team of Claude agents on one task: a lead plans, workers do the
pieces, reviewers check them, findings go into a structured store. README.md says
what it does and how to run it.

## Where things are

- `taskswarm/orchestrator.py`: the schedule and the hand-offs. No judgment lives here.
  `task_job.py` is one task from start to settled (work, review, rework, the owner's
  decision), `final_review.py` the review of the deliverable, `progress.py` what can
  start and what waits.
- `taskswarm/agent.py`: one agent's loop of model calls and tools. `terminal.py`: its
  bash tool and its sandbox's lifetime. `outcome.py`: how an assignment ends.
- `taskswarm/plan.py`: the plan's gates. `store.py`, `schema.py`: the store, a record's gates.
  `observations.py`: a key's records. `corrections.py`: changes. `derivations.py`: a derived record's inputs.
- `taskswarm/channels.py`: channels, where agents post tips for each other.
- `taskswarm/tools.py`: the tools every agent has. `handlers.py`, `hand_in.py`,
  `store_tools.py`: what each does, and who may do it.
- `taskswarm/prompts/system.md`: what every agent is told. `prompts.py`,
  `assignments.py`: the texts built for one agent and one assignment.
- `taskswarm/sandbox.py`, `confinement.py`, `safeio.py`: what keeps agents inside their
  folder.
- `taskswarm/library.py`: the convention of a `--data` library and its check.
  `library_write.py`: writing its lists, held while a run not yet finished still reads one.
- `connectors/`: scripts that turn regulators' open files into the tables a run gets
  with `--data`, and a description of each table. Not part of the tool; no data here.
- `Makefile`: every gate. `tools/`: the checks and the merge queue behind its targets.
  `.claude/skills/`: how a batch of issues, a merge and an independent review are done.
  `.claude/agents/`: who does each part of that, and on which model.

## Rules

- **A rule a check can hold is a check.** What the lead or a worker must do is
  enforced in `plan.py`, `store.py` or a handler, with a message that says what is
  wrong and what to do. The prompt explains; it is not the enforcement.
- **Tools and the system prompt are identical for every agent of a run**, whatever
  its role, so they share one cache. Role-specific text goes in the first message;
  role limits are enforced when a tool is handled.
- **Every number an agent is told comes from `RunConfig`** and is the number the
  code enforces.
- **Agents are told every limit that affects them**, in plain words.
- **An agent's conversation is append-only.** The only thing that shortens it is a
  compaction.
- **State is written before the next step**, so a killed run resumes. Anything new
  that a run needs to continue goes in the database or the run folder, not in memory.
- **The orchestrator never trusts a path an agent gave it.** Files in agent folders
  are read through `safeio`; the sandbox never mounts the user's home.
- **A change to the sandbox comes with an escape test.**
- **Every run folder explains itself.** `taskswarm/readme.py` writes `<run>/README.md`
  from the database and the store each time a run starts or stops: what was asked,
  where each kind of file is, the store's fields. The tool writes it, not an agent.
  Anything new a run leaves in its folder gets a line there.
- **Run data never goes in the repository.** Machine-specific settings go in
  `*.local.*` files.
- **Whoever holds a task decides how to do it.** Prompts and briefs hand out a result
  to reach and how it is checked, never the steps. An agent goes back to whoever gave
  it the task only for something it can't do without, or to say a premise is false.
- **One task has one owner, and only the owner changes what the task is.** A worker
  may contest a premise, never override it. The owner's answer is stored on the task
  (`tasks.decisions`) and shown to the reviewer; a new way to change a running task
  goes through the owner and is recorded the same way.
- **A review's result goes to whoever can act on it.** Wrong work goes back to its
  worker (`fail`); right but incomplete work goes to the task's owner (`partial`,
  settled with `decide`), never back to the worker as a failure. Only `fail` counts
  toward `max_attempts`. A new kind of review result needs the same answer first: who
  can do something about it? What an owner accepts as missing is stored on the task
  (`tasks.gaps`) and shown wherever the task's report is shown.
- **Checking the work is not checking the plan.** A review compares work with its
  brief; it can pass every task of a plan that stopped making sense. So what a plan
  rests on is tested by a task marked `checkpoint` (`tasks.checkpoint`, the question;
  `tasks.holds`, the reviewer's answer), and that task waits in `held` for its owner's
  ruling whatever the answer (`handlers._decide`): nothing blocked by it starts first.
  The verdict and the answer are separate on purpose: correct work that shows a "no"
  passes. In a real run a fleet estimate was right for 4 of 39 test cases and the
  ranking, the city studies and the report were built on it all the same.
- **A check compares, it never adjusts.** No prompt or brief gives a figure as a
  target. In the same run the team divided every estimate by 26 so that the sum
  matched a published total, which destroyed the estimate; the brief had asked for
  that total to be "checked".
- **Findings are re-checked by the reviewer that made them.** A task's reviewer and
  the final reviewer keep their conversation across rounds (`Orchestrator._review`,
  `_final_job`); a new one takes over, with the earlier findings, only when it can't
  continue. A new reviewer starting over finds a different list of small problems each
  time, and work whose substance is right runs out of attempts (seen in a real run).
- **A limit is announced before it stops anyone.** One schedule (`config.NOTICES`: 80%,
  every 5%, every 1% from 95%) serves the run's budget and an agent's calls for one
  assignment. The budget is told to the lead and to the workers at work, never to
  reviewers: a review is not cut short for money. The calls limit is told to whoever is
  spending it and is a hard stop. Without the notices, workers spent every call on
  useful work and never handed any of it in (seen in a real run).
- **Searches are a shared limit, counted outside the sandbox.** The sandbox's search
  port leads to the run's gate (`searches.py`), not to SearXNG, so every search counts
  however it is made and none goes around the count. A run has `max_searches` (100) for
  everyone; the same schedule of notices applies, and past the limit a search is
  refused. Fetching a known address is not a search. A search the engines behind
  SearXNG refused to answer is not counted, and the agent is told it says nothing about
  what exists: one run read blocked engines as "nothing published" (seen in a real run).
- **The store is corrected in the store.** A wrong record is updated or deleted
  (`Store.change`), never left in place with the right version kept in a file. Who
  may change a record follows who owns the task that wrote it; every change is
  all-or-nothing, passes the write gates, leaves the records of one key in agreement,
  and is logged without the old content.
- **A plan the user gives passes the same gates as one an agent sets** (`plan.give`),
  and no planner is called for it.
- **A channel post is a tip: it wakes nobody and changes no task.** Posts ride along
  with something an agent is given anyway (a command's result, the text that woke
  it). Anything that needs an answer or changes a task goes by `send_message`.
- **No one hands work to a stronger model than its own** (worker <= lead <= planner,
  `RunConfig.problems`). The user sets the ceiling before the run (`--lead`) and the
  default (`--worker`); inside that, the plan may give a task its own `model`
  (`tasks.model`, checked in `plan.apply`), at most its owner's, and only one whose
  calls an agent's budget covers. `Run.call_settings` is the one place that decides
  which model an agent's calls use. A reviewer runs on the model of the work it checks.
- **Splitting is bounded by checks, not by trust**: depth (`max_depth`), width
  (`max_subtasks`, never one piece), money (a sub-team spends its parent task's
  budget) and scope (only the lead sets the goal and the store's structure). A new
  way to hand work down gets the same four bounds.
- Tests drive whole runs with a scripted model (`tests/conftest.py`); a behavior
  change gets a test there.
- **Every run against the real API gets an entry in `smoke-log.local.md`**
  (gitignored): the command, the setup, the cost per agent, and what it showed,
  including what went wrong. Its run folder is kept. Read the log before changing how
  agents are prompted or scheduled.

## How we work

How we talk about the work and decide what is worth building. The user can override
any rule in this file, with a reason that still holds.

- **The project serves its development first.** First make developing it faster and
  less work (tests, gates, tools), then make the tool better, then use it. A feature
  that needs a refactor gets the refactor first, as its own branch, merged before it.
- **A request is a suggestion.** Weigh it before building: is it the best idea for the
  project, and the best way to get what the user wants? Say so when it isn't, and
  propose the better shape.
- **Solve the problem, not the solution.** Hold a clear picture of the problem before
  anything is built. If you don't have it, ask: a question is welcome, building on a
  guess is not.
- **Readable first, then tight.** Compact code serves reading it; where the clearest
  version isn't the densest, leave it clear.
- **Cut what doesn't justify itself.** Say so when something isn't earning its place.
  Removing it, or folding it into something else, is the best outcome.
- **Take the initiative.** Claude proposes freely anything that makes the tool or its
  development better, a rule here included. **It waits for the user only when** a
  change goes against this file or changes a **decision** (what agents are told: the
  system prompt, a tool's description, a message; what a gate refuses; the format of
  the store or of a run folder, and how the folder of a finished run is read; what the
  sandbox allows; a default in `RunConfig`; a rule in this file), or when several
  options are valid, none clearly wins, and the choice is costly to undo.
  **Everything else Claude decides**, taste included: it names the choice and why in
  the pull request and goes on, and the user overrules what they want to. Making a
  description true or complete (a README, a comment, a docstring, a skill, this file)
  is never a decision, and neither is adding the check for a rule already written down.
- **Nothing that spends the user's money is done on initiative.** A run against the
  real API (`task-swarm run`, `task-swarm resume`, `make live-check`) is asked first,
  every time. No test calls it.

## Issues and pull requests

### Issues

An issue is the purpose and direction of a piece of work, written before it. A future
Claude reads it cold, with nobody to ask, so it says what problem it solves and what
done looks like. Its plan may not survive the code: let what you find refine it, and
never treat an incomplete issue as a reason to stop. When the work diverges, the pull
request is the source of truth for what was done.

**What needs a person is said under `## For a human`**, in an issue as in a pull
request: unticked `- [ ]` items, each one thing only the user can do (a run against
the real API, a look at what a real run left, a check on their machine). It is said
where the work is described, so nobody finds out at the end. A decision that is the
user's is not an item there: it is settled in the issue or asked in the box (below). An item never holds the
work: the coder carries it into the pull request and carries on.

**File only a problem someone hit**: the work, a test or a run ran into it (a wrong
result, something the work needed), or Claude can name the input that reaches it as a
crash, data loss, money spent unasked or a way out of the sandbox. Anything less (an
edge nobody reaches, a test that could be stronger, a nit) is never an issue: a line
in the pull request, or dropped. A finding in the way is folded into the task at
hand; one that passes is filed right away, not saved for the end. **A change that
waits for the user is never folded in** (*Take the initiative* says which); a bug or
a documentation fix never waits.

**Labels** (`make labels` creates them):

- **Type** (one): `infrastructure` (tools and guardrails for developing: CI, gates,
  the test harness; none of it runs in a swarm), `architecture` (the structure and its
  conventions: who owns what, the formats of the store and the run folder, the
  sandbox's boundary), `fix` (something broken or overlooked), `foundation`
  (groundwork inside the tool that later features stand on), `feat` (something new the
  tool can do), `documentation`.
- **Size** (at most one, beside the type): `refactor`, a big change. It sends the
  pull request to the independent review.
- **Coder** (at most one, beside the type): `sonnet` sends a clear issue to a Sonnet
  coder. `issue-batch` (*Which coder*) has the test; in doubt, no label.
- **Stage** (at most one): `planning` and `human`. Both mean do not start, and they
  are the only thing that does: an issue with neither can be started the moment it
  exists. Claude settles a design by stating the decisions with a recommendation
  each; the user answers, and the answers go into the issue. `human` is for what an
  agent cannot finish alone.
- **The box**: what waits for the user (*Take the initiative*), met while they are
  away, is one comment in the open issue `Decisions for the user [YYYY-MM-DD]` (the
  day it opened; labelled `human`; first line `questions for the user, not work; never
  started.`), never a body edit and never a `planning` issue per question:
  `- [ ] <the question, in one sentence>`, then what shows it, where it was found, and
  Claude's recommendation. No box open: open one. Whoever reads an answer carries it
  out, says so under it, and closes the box once all are answered. It is never a place
  to ask an opinion.
- **`agent`**: on every issue Claude files without being asked.

**Priority: `infrastructure`, `architecture`, `fix`, `foundation`, `feat`;
`documentation` never waits.** A missing gate and a missing boundary hold up
everything after them, then what is broken, then groundwork, then what is new. It
orders what is merged, not what is worked.

**The dependency graph is the plan.** Record how issues relate with GitHub's
*Blocked by* and sub-issues. Split by responsibility, never to have more running:
sub-issues that all land in one file are one branch.

**Assignment.** No assignee means free to take. When work on an issue really starts,
assign the user and tell them.

**Three skills hold the steps**: `issue-batch`, `ci-merge` and `independent-review`.
The agents in `.claude/agents/` (`coder`, with `coder-sonnet` on Sonnet, `reviewer`,
`merge-fixer`) hold who does them, on which model, and each role's standing rules, so
a brief carries only what one branch adds. This file holds the rules and the reasons.
Where they disagree, this file is right and the skill or the agent is fixed in the
change that finds it.

### Pull Requests

- A pull request that closes an issue says `Closes #N`, with the number checked.
  **A fix carries a test that fails without it.**
- **Nobody reads the code line by line.** The gates, CI and the independent review
  are what keep the code right, so no pull request waits for a person to read it. If
  a change only feels safe once a person has read it, a gate is missing: that is an
  `infrastructure` issue.
- **Every pull request is assigned to the user.**
- **When to merge depends on how the work started.** In a batch (`issue-batch`),
  starting the batch is the approval. In a conversation, the pull request stays open
  while the user is still adding to it, and merges on their word. One that only
  updates dependencies is approved with no asking (its review still owed where it
  touches a trigger's path), unless it changes the `anthropic` version: that one waits
  for a live check. Either way, once
  approved it is labelled `queue` and the merge queue (`make queue`, `ci-merge`)
  merges it when CI is green.
- **"Do" an issue means the whole chain**, with no asking between steps: assign the
  user, make the worktree, implement, run the gates, push, open the pull request.
- **If you can't finish**, don't go silent: push what you have, leave the pull request
  a draft, comment what blocks it, and tag the user.
- **A pull request the gates cannot fully judge gets an independent review before it
  merges**: the sandbox and file safety, the gates on the plan and the store, the
  schedule and the money, what agents are told, CI and the gates, a refactor. The
  `independent-review` skill keeps the reviewer unbiased.
- **Decisions are written down, never waited on.** A call the issue left open is
  yours unless *Take the initiative* keeps it for the user (then the pull request is a
  draft that names it, and with the user away it goes in the box): follow what points
  the way (a rule here, the code's own conventions, earlier decisions) and record it,
  with its reason, in the pull request.

## Working agreement

- **Committing and pushing are your call; merging is not.** Commit and push when a
  meaningful part is done and its gates are green, on your own branch, never on
  `main`.
- **One worktree per branch**, under `.claude/worktrees/<name>`, made off the latest
  `main` and pushed under the same name. Each worktree has its own `.venv` (`uv sync`).
- **Don't multiply Markdown.** No new Markdown file without asking the user first.
- **A convention a machine can check is a gate, not a sentence.** It is the tool's
  first rule applied to developing it. A new convention ships with its check; the
  check has tests (a case it must flag, one it must pass), runs in `make check` and in
  CI, takes an exception inline with a written reason, and says what is wrong and what
  to do. What a check enforces is not repeated here.
- **Memory is the developer's; what the project follows lives in the project.**
  Claude's local memory holds the developer's preferences and their machine's setup.
  Anything the project should follow goes in this file, a skill or a doc.
- Code, comments and docs are in English.

## The gates

One `Makefile` defines every gate, and CI runs those exact targets. No check runs
only in CI or only locally.

```
make check       # everything: lint, tools, test
make lint        # ruff, the formatter, ty (types), and the house lint (length, markers, silences)
make tools       # the repository tools' own tests, and the docs lint
make test        # the project's tests
make fix         # apply the formatter and the safe lint fixes
make setup       # once per clone: each commit then runs the lint gates
make live-check  # not a gate: one small paid run against the real API, asked first
```

**The gates are green before a push**, and `make check` before a pull request is
marked ready. A red gate is never handed off as "probably there before": run it on
`origin/main`, and only if it is red there too, say so with the output.

The tests start real sandboxes (`systemd-run`, `pasta`, `bwrap`), on this machine
and in CI. They call no API.
