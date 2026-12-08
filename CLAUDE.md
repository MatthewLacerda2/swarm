# CLAUDE.md

**swarm** runs a team of Claude agents on one task: a lead plans, workers do the
pieces, reviewers check them, findings go into a structured store. README.md says
what it does and how to run it.

## Where things are

- `swarm/orchestrator.py`: the schedule and the hand-offs. No judgment lives here.
  `task_job.py` is one task from start to settled (work, review, rework, the owner's
  decision), `final_review.py` the review of the deliverable, `progress.py` what can
  start and what waits.
- `swarm/agent.py`: one agent's loop of model calls and tools. `terminal.py`: its
  bash tool and its sandbox's lifetime. `outcome.py`: how an assignment ends.
  `leaving.py`: the compaction owed to an agent that went idle, which nothing waits for.
- `swarm/plan.py`: the gates on the plan. `swarm/store.py`, `schema.py`: the
  store, and the gates a record passes. `observations.py`: the records of one key.
  `corrections.py`: `Store.change`. `derivations.py`: what a derived record was
  computed from. `copies.py`: the copy of what a record was read from. `personal.py`:
  what the store flags as personal data.
- `swarm/channels.py`: channels, where agents post tips for each other.
- `swarm/tools.py`: the tools every agent has. `handlers.py`, `hand_in.py`,
  `store_tools.py`: what each does, and who may do it.
- `swarm/prompts/system.md`: what every agent is told. `prompts.py`,
  `assignments.py`: the texts built for one agent and one assignment, the first
  message of every role but the planner's. `planner.py`: what the planner is told, its
  assignment and, on a resume, its limits again.
- `swarm/sandbox.py`, `confinement.py`, `safeio.py`: what keeps agents inside their
  folder.
- `swarm/library.py`: the convention of a `--data` library and its check.
  `library_write.py`: writing its lists, held while a run not yet finished still reads
  one. `library_draft.py`: a table's card drafted from its Parquet files.
- `connectors/`: scripts that turn regulators' open files into the tables a run gets
  with `--data`, and a description of each table. Not part of the tool; no data here.
- `Makefile`: every gate. `tools/`: the checks and the merge queue behind its targets.
  `.claude/skills/`: how a batch of issues, a merge and an independent review are done.
  `.claude/agents/`: who does each part of that, and on which model.

## Rules

**The tool's own rules are in `swarm/CLAUDE.md`**, each with its reason: what
agents are told, what the gates hold, the store, the money, the sandbox. It is loaded
with any file under `swarm/`; read it before changing what a run does, a test of
it included. Here stay the ones about developing:

- **Run data never goes in the repository.** Machine-specific settings go in
  `*.local.*` files.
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
  sandbox allows; a default in `RunConfig`; a rule here or in `swarm/CLAUDE.md`), or
  when several options are valid, none clearly wins, and the choice is costly to undo.
  **Everything else Claude decides**, taste included: it names the choice and why in
  the pull request and goes on, and the user overrules what they want to. Making a
  description true or complete (a README, a comment, a docstring, a skill, this file)
  is never a decision, and neither is adding the check for a rule already written down.
- **Nothing that spends the user's money is done on initiative.** A run against the
  real API (`swarm run`, `swarm resume`, `make live-check`) is asked first,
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
  hits a trigger), unless it changes the `anthropic` version: that one waits
  for a live check. Either way, once
  approved it is labelled `queue` and the merge queue (`make queue`, `ci-merge`)
  merges it when CI is green.
- **Which dependency changes owe a review is `tools/review_triggers.py`'s** (an
  addition, or a named package moving to another major version, does; a removal does
  not). What no check can see is yours: an update known to break something (its
  changelog says so, or a gate goes red) is a change to the code, whatever its number.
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
  the way (a rule here or in `swarm/CLAUDE.md`, the code's own conventions, earlier
  decisions) and record it, with its reason, in the pull request.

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
