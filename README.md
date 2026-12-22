# swarm

Give it a task; a team of Claude agents, organized like a company, finishes it and
checks its own work. It is the "deep research" idea as a tool you run yourself: a
lead plans, workers each do one piece in parallel, a reviewer checks every piece, and
what the team finds goes into a structured store where every record names its source.

"swarm" is a working name.

## How it works

```
task ──> planner ──plan──> lead ──> tasks (a dependency graph) ──> deliverable ──> final review
        (stronger model)              │
                                      ├─ worker does one task ──report──> reviewer ──pass──> done
                                      │     │   ▲                            │  │
                                      │     │   └────── findings ◄── fail ───┘  └─ partial ──> the task's owner
                                      │     │        (wrong work, up to 3 times)    decides: accept, or send back
                                      │     └─ may split its task once into sub-tasks it owns
                                      └─ a task starts when everything it is blocked by is done
```

- **A stronger model drafts the plan.** A good plan lifts every worker under it, so
  by default the first draft is written by Claude Opus 5.5 in one or two calls, and
  the lead and the rest of the team run on Claude Haiku 5.5. The planner is skipped
  when the budget is too small for it (under about US$ 1.96), or with
  `--planner none`; then the lead plans. A run given a planner never goes on without
  its plan: if the planner ends without one the gates accept, the run stops and says
  why, and `swarm resume` gives the planner another turn.
- **You choose who runs on what, before the run:** `--planner`, `--lead` and
  `--worker` take `haiku`, `sonnet`, `opus` or `fable`. Price it by how much the task
  matters and how hard it is. One rule is enforced: no one hands work to a stronger
  model than its own, so worker <= lead <= planner; a run that breaks it doesn't
  start. A reviewer runs on the model of whoever's work it checks. The per-agent caps
  grow with `--budget`, and a run whose caps can't cover its models is refused with
  the numbers to set.
- **A task can run on a model of its own.** `--worker` is what tasks run on by
  default; the plan may give one task a stronger `model`, up to its owner's (the
  lead's for the lead's tasks, a worker's own for the pieces it splits off). That
  puts the expensive model where judgment is: a task that splits its work and puts
  the pieces together, or a checkpoint, on Sonnet, and the volume on Haiku. Agents
  are told what a call costs on each model they may hand out.
- **The lead owns the plan and puts the result together; it doesn't do the pieces.**
  The plan sets the goal, how the finished work will be checked (`done_when`), the
  structure of the store, and the tasks. Each task has a brief that stands alone and
  a `verify` that says how to check it. The plan can change at any time.
- **Whoever holds a task decides how to do it.** Tasks hand out a result to reach,
  not steps to follow. A worker goes back to whoever gave it the task for two things
  only: something it can't do the task without, or a premise in its brief that turned
  out to be false.
- **A worker may contest a premise, never override it.** One task has one owner (the
  lead for its tasks, a worker for the sub-tasks it made), and only the owner changes
  what the task is. The owner's answer is recorded on the task as a decision, and the
  reviewer checks the work against the brief plus those decisions: work that departs
  from the brief on the worker's own judgment doesn't pass.
- **A worker may split its own task into sub-tasks**, which it then owns: their
  reports come to it, and it still hands in the whole task. What keeps that from
  running away: a sub-task can't be split again; a task splits into two to six
  pieces; the sub-team spends its parent task's budget, not new money; only the lead
  sets the goal and the store's structure.
- **The dependency graph is the schedule.** A task starts when the tasks it is
  blocked by have passed review, and its worker is handed their reports. Everything
  else runs in parallel.
- **Workers return a summary, not their context.** The lead carries each task's
  report (at most 4,000 characters), never how it was done.
- **Nothing counts as done until someone else checked it.** Every report goes to a
  reviewer with a fresh memory, who sees the brief, what to verify and the report,
  and re-does the checks: opens files, re-fetches sources. The finished deliverable
  gets the same treatment against `done_when`.
- **A review has three results, and each goes to whoever can act on it.** `pass`
  closes the task. `fail` (something is wrong, or missing and within reach) goes back
  to the worker with the findings. `partial` (what was delivered is right, something
  asked for is missing, and trying again would not get it) goes to the task's owner,
  who settles it with `decide`: accept the task as delivered, or send it back with
  what to do instead. Nothing blocked by the task starts until then. Only `fail`
  counts against the task. A worker says what it could not deliver and why in its
  report (`not_done`), and the reviewer checks that reason before accepting it.
  What an owner accepted as missing stays on the task and is shown to the tasks that
  build on it, to the final reviewer and in the run's README.
- **A checkpoint stops the plan when what it rests on fails.** A task that tests
  something later tasks are built on (that a quantity can be estimated, that a source
  has what is needed) can be marked `checkpoint`, with the question it answers. Its
  reviewer gives two answers: a verdict on the work, and `yes`, `no` or `unclear` on
  the question. Whatever the answer, nothing blocked by the task starts until its
  owner has read the result and ruled with `decide`, and the ruling is recorded and
  shown to the tasks after it and to the final reviewer. Without it a plan is a
  straight line: in one real run an estimate failed its own test and the team built
  two ranked lists on it anyway.
- **The team tries to disprove what it concludes.** A claim the plan tests is a
  checkpoint whose question is whether the claim survives a search for evidence
  against it. A conclusion the findings produce (a cause, a trend, a ranking, that
  something does not exist) gets a task the lead adds before writing the deliverable,
  which searches for evidence against it; the deliverable says with each conclusion
  what was searched for and what came back, and the final reviewer checks that it
  does. This is guidance, not a gate. In one real run the report read "0% MEI" as a
  fact about barber shops when it was an artifact of the register, and every review
  passed it.
- **The deliverable says how sure it is in five fixed words.** It keeps apart what a
  source says, what the team concluded and what is missing, and gives each conclusion
  one word of a scale that is the same in every run, in the manner of ICD 203 (the US
  intelligence community's standard for analytic writing): *almost certainly*
  (more than 9 chances in 10), *likely*, *as likely as not*, *unlikely*, *almost
  certainly not* (less than 1 in 10). The system prompt defines each word once; the
  final reviewer checks that the scale was used and that each word follows from the
  records behind the conclusion. Without it each lead said how sure it was in its own
  way, and two deliverables could not be compared.
- **A reference figure is a check, never a target.** Workers are told not to scale,
  shift or filter a result until it agrees with a known figure, and reviewers not to
  pass work that did. Planners are told to give such a figure as something to
  compare with, not as the answer to expect.
- **A reviewer checks its own findings.** The first review of a task, and of the
  deliverable, is a full one. When the work is handed in again, the same reviewer
  checks that each finding was fixed instead of a new reviewer starting over with a
  new list (up to three reviews). A new reviewer takes over, with the earlier
  findings, only when the first can't continue. A deliverable that is right in what
  it says but could not be made complete ends the run as `done_with_gaps`, with what
  is missing listed.
- **The store is structured before the work starts.** The lead declares collections
  and fields in the plan; every write is checked (`swarm/schema.py`). A record
  with an undeclared field or a wrong type is refused with the reason, and so is one
  that doesn't say where it came from and what that is worth: `source` (a URL, or
  `data:<path>` for a table in the `--data` folder, which must be there), `retrieved`
  (the day it was read), `source_type` (`register`, `filing`, `own`, `news`,
  `aggregator`, `forum` or `other`), `self_reported` (the subject speaking about
  itself) and `as_of` (the date the information refers to, or `unknown`). These are
  facts a reviewer can check against the page, not a grade of how reliable it is.
  Two records with the same key that differ in the collection's `value` fields (every
  declared field, where it names none) are a conflict: the first is kept, and the one
  not stored is logged as a signal (`signals.jsonl`).
- **A stored record can be corrected or removed** (`store_update`, `store_delete`), by
  the agent that wrote it or by the owner of its task; the lead can change any. The
  corrected record passes the same checks, a change is applied whole or not at all,
  and what was done to which records, by whom and why is logged in `changes.jsonl`.
  The old content is not kept, so a record that should never have been stored is
  really gone.
- **Messages are direct and by name** (`send_message`), like Claude Code's
  SendMessage: to the lead or to a task's worker, and an agent that already handed
  in is woken with its memory intact to answer. Results don't travel by message;
  they go in reports and in the store.
- **Channels carry tips between agents** (`post`, `swarm/channels.py`), like
  Slack channels: each has a name by theme and a creation time, each post says who
  wrote it and when, and a post is at most 1,000 characters. A worker that finds out
  a site limits requests says so once, and the others are shown it with the result
  of their next command. A post wakes nobody and changes no task. The store is for
  what was found; a channel is for what helps the work along.
- **The plan's rules are checks, not advice** (`swarm/plan.py`): a task without a
  way to verify it, a brief too short to stand alone, a dependency on a task that
  doesn't exist or a circle of dependencies is refused, and the refusal names every
  problem.

Under it, reused from an earlier project of the same name, whose repository is gone:

- **Sandbox** (`systemd-run` + `pasta` + `bwrap`): every agent has a terminal with
  internet access, sees the system read-only, and can write only in its own folder.
  The user's home and other drives are not mounted at all.
  `tests/test_sandbox_escape.py` tries every way out it knows (writing outside the
  folder, reading the user's home, reaching the LAN or other host ports, gaining
  privileges, outliving a timeout); all must fail.
- **Budget:** every model call first reserves the worst case for its estimated prompt:
  written to the cache, except what the agent's own last call sent while that call's
  cache entry is surely alive (48 minutes of its hour; never on the planner's five-minute
  cache), read from the cache; at the long-prompt price whenever the prompt could be
  over that line. A call that fails after the API accepted it is counted at what is
  known of its cost. So parallel agents pass the hard stop only by a call whose prompt
  is well over its estimate and mostly written to the cache, or whose cache was missed
  (dropped early by the API, or expired while a long run of retries waited). At
  the run budget no new task starts and the lead is
  asked to deliver; at the hard stop (1.2 x) the run pauses and can be resumed with
  more. Each agent has its own cap, and so does each top-level task with everything
  under it. A call whose worst case does not fit what is left of them is made with a
  shorter reply that fits, or, when that reply would be under a quarter of the agent's
  limit, not made and the agent stops. So an agent passes its cap only by one call whose
  cache was missed; a sub-team working at once can pass its task's by the calls it has
  in flight.
- **Limits are announced.** The lead and the workers at work are told when 80% of the
  run budget is used, then at every 5%, then at every 1% from 95%, and asked to put
  what is left where it is worth most. An agent gets the same notices about its own
  calls for one assignment (150 by default); at the limit it is stopped at once.
- **Web searches are limited per run.** A run has 100 searches for the whole team
  (`--set max_searches=300` changes it, `0` removes the limit). Every search shows the
  count, `search --left` gives it without searching, the same notices apply, and past
  the limit a search is refused. Reading a page whose address is known is not a search.
- **Cost:** every agent shares one cached prompt, whatever its role. A Haiku agent's
  conversation is compacted at 85,000 tokens, before Haiku's price steps up at 100,000;
  one on another model at 200,000 (`--set compaction_trigger_flat=...`), and, past
  85,000, also as it goes idle, while that is cheap, holding up only its own next turn:
  always, except the lead, whose memory is kept while its money left would pay for
  reading it all again after a long wait. The planner, whose cache is never counted on,
  keeps 85,000. After a resume, an agent's first call reads its whole conversation at
  full price, so an agent short of money can be stopped there.
- **Resumable:** all state is in SQLite and plain files, written before each next
  step. A run killed by a crash or a power cut continues with `swarm resume`.

## Requirements

Linux with user namespaces, `bwrap`, `pasta` (passt), `nft`, systemd (user session),
Python 3.14 and `uv`, an Anthropic API key. Docker for SearXNG, which is what the
agents' `search` command talks to.

Every sandbox is a user namespace. Ubuntu 23.10 and later let a program make one only
under an AppArmor profile that allows it, and bwrap has none by default, so turn the restriction
off before the first sandbox starts:
`sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0` (and put
`kernel.apparmor_restrict_unprivileged_userns = 0` in a file under `/etc/sysctl.d/` to
keep it after a reboot).

A sandbox has its own loopback, so it cannot reach a DNS server on the host itself.
Where `/etc/resolv.conf` is systemd-resolved's stub on 127.0.0.53 (the Ubuntu default),
a sandbox is given the servers the stub forwards to
(`/run/systemd/resolve/resolv.conf`) instead. A machine whose only DNS server is on
the machine itself, with nothing of systemd-resolved's to read, can start no run, and
neither can one that knows no DNS server yet (the network still down): the message says
which.

## Quick start

```bash
uv sync
cp services/searxng/settings.example.yml services/searxng/settings.yml   # set secret_key
(cd services/searxng && docker compose up -d)
cp deploy/swarm.slice ~/.config/systemd/user/ && systemctl --user daemon-reload

mkdir -p ~/.config/swarm && chmod 700 ~/.config/swarm
# put your API key (only the key) in ~/.config/swarm/anthropic.key, then:
chmod 600 ~/.config/swarm/anthropic.key

make setup                                     # once per clone: each commit runs the lint
make check                                     # every gate: lint, tools, the tests (sandbox escapes included)

uv run swarm run --budget 0.60 "Market survey of open-source vector databases: ..."
uv run swarm run --budget 5 --lead sonnet --worker haiku --data ~/datasets "..."
uv run swarm status <run>
uv run swarm transcript <run> lead        # or a task id, <task>.review1, final.review1
uv run swarm resume <run> --budget 2      # after an interruption, or to add money
uv run swarm list

uv run swarm plan <run> > plan.json       # the plan a run started from
uv run swarm run --plan plan.json "..."   # start from your own plan; no planner is called
```

A run's exit code is 0 when the final review passed (`done`) or found the result right but
incomplete (`done_with_gaps`); anything else is 1.

**Bringing your own plan.** `--plan` takes a JSON file with what the `plan` tool takes:
`goal`, `done_when`, `collections` and `tasks` (each with `id`, `title`, `brief`,
`verify`, `blocked_by`). It is checked like any plan; if a check fails the run does not
start and every problem is listed. The lead owns it from the first minute and can
still change it. This is the cheapest way to a good run: think the task through
beforehand, with a model or without, and hand in the result.

**A library of data.** A folder you give runs again and again with `--data`
pays off only if an agent can tell at once whether what it needs is in it. Keep each
table in `data/<source>/<table>/` with a README.md that opens with a card of fixed
fields, and let the tool write the list of tables into the folder's README.md, which
every agent reads. What is true of a source (its fields, its traps, where it blocks) goes
in `lessons/<source>.md`. A library never holds what an earlier run concluded: a
conclusion can be wrong, and a team handed one stops looking. Keep run folders, reports
and the lessons of a subject in a folder beside the library that no run is given;
`library check` names anything at the top but `README.md`, `data/` and `lessons/` (a
`runs/` folder, say) as a problem. Hidden files are not checked, and runs are given them.

```bash
uv run swarm library check ~/library           # what breaks the convention; changes nothing
uv run swarm library check --write ~/library   # and write the lists, once the rest passes
uv run swarm library check --help              # the convention: layout, names, the card's fields

uv run swarm library draft ~/library/data/rais/jobs          # a card drafted from the table's Parquet files
uv run swarm library draft --write ~/library data/rais/jobs  # written as that table's README.md
uv run swarm library draft --all --write ~/library           # one for each table without a README.md
```

A draft fills in `files` and `columns` from the files and leaves `<fill in: ...>` for the
rest, which `library check` refuses until you write it; when a column holds dates, the
`period` placeholder suggests their span, for you to confirm. Drafting reads Parquet with pyarrow, the `parquet` extra
(`uv sync --extra parquet`; `uv sync` installs it with the development tools anyway). A
run given a library that fails `library check` prints its first problems before it
starts, and starts all the same.

## Working on swarm

One `Makefile` holds every gate, and CI runs those same targets
(`.github/workflows/ci.yml`), so nothing is checked only in one place.

```bash
make check        # everything below; run it before a push
make lint         # ruff check, ruff format --check, ty check, the house lint (tools/house_lint.py)
make tools        # the repository's own tools and their tests (stdlib only)
make test         # uv run pytest: whole runs with a scripted model, on real sandboxes
make fix          # the formatter and ruff's safe fixes
make setup        # once per clone: each commit runs `make pre-commit` (the lint, never the tests)
make live-check   # one small real run, against the API; it says what it costs and asks first
```

The tests need what the Requirements above list, and no API key and no SearXNG.
`make live-check` is the only target that spends money: it is never part of
`make check`, and no CI job, test or agent runs it. `LIVE_BUDGET=` and `LIVE_TASK=` change
the run. It sends nothing unless a person types `y` at a terminal; without a terminal it
refuses. Every real run gets an entry in `smoke-log.local.md`.

The lint and the tools run on a plain `python3.14` on `PATH` (`uv python install 3.14`
puts one in `~/.local/bin`), never on the project's virtualenv.

## Where results go

Not in this repository. Each run has a folder under `~/.local/share/swarm/runs/`
(change it with `runs_root` in `swarm/config.local.toml` or `SWARM_RUNS`):

```
<run>/README.md        what the run was and where everything is, written by the tool
<run>/task.md          the task as you gave it; every agent can read it again at /task/task.md
<run>/deliverable/     the file the lead handed in
<run>/store/           <collection>.jsonl, schema.json, signals.jsonl, changes.jsonl
<run>/channels/        <channel>.jsonl: what agents told each other
<run>/work/<agent>/    each agent's files
<run>/outputs/         full output of every command
<run>/run.db           the plan, tasks, conversations, costs
```

Machine-specific settings go in files named `*.local.*`, which git ignores (see
`swarm/config.local.example.toml`).

## What it costs

Measured on a five-product market survey (35 sourced records, every piece reviewed
against its sources):

| who planned | tasks | time | cost |
|---|---|---|---|
| the lead (Claude Haiku 5.5) | 5, one per product | 5 min | US$ 0.05 |
| the planner (Claude Opus 5.5) | 2, one per kind of source | 8 min | US$ 0.15, of which the plan is 0.09 |

On a task this small the plan costs more than the work. The planner earns its price
when the work under it is much larger than the plan. Expect a team to use several
times the tokens of one agent doing the same task; what that buys is independent
checking and parallel work.

## Limits today

- **A checkpoint forces a recorded decision; it cannot force a good one.** In the
  first real run with one, its reviewer answered `no` on a fleet estimate, and the
  lead recorded why and redefined the three tasks built on it before they started.
- **A reviewer checks a record against its source, not how the source was read.** Two
  runs stored different entry prices for the same product, one from the page's hidden
  structured data and one from the visible page, and both passed review.
- **The tool checks a record's shape, agents check its truth.** `store_write` refuses
  a record without a source URL, but whether the page says what the record says is
  checked by reviewers, who sample. A sampled check can miss a wrong record.
- **A very small task isn't split.** The lead may do it alone; it still gets the
  final review.
- **Built for research, not for writing code together.** There is no shared
  repository with merges, as the earlier swarm had.
- **Models:** `swarm/config.py` has prices for Claude Haiku 5.5, Sonnet 5.5 and 5.6,
  Opus 5.5 and 5.6, and Fable 5.2. `sonnet` and `opus` mean 5.6; a 5.5 goes by its full
  id. The default planner is still `claude-opus-5-5`, so `--lead opus` needs
  `--planner opus` or `--planner none` beside it. Run for real so far: Haiku workers, a
  Haiku or Sonnet 5.5 lead, an Opus 5.5 planner. Neither 5.6 has been run for real yet;
  they, Opus or Fable as lead or worker, and Fable as planner (which needs a run budget
  of about US$ 2.20 or more), are covered by scripted tests only.
- **Waiting inside a command is refused, but only the plain case.** In one run a
  Sonnet lead slept two minutes inside a command instead of ending its turn. Now a
  command that sleeps 15 seconds or more is not run while its agent has tasks open.
  A loop of short sleeps still gets through.
- **A run resumed with other instructions loses the thinking its agents had done.** The
  `--budget`, a `--set` and the `--data` folder's `README.md` are part of every agent's
  instructions, and the API ties an agent's saved thinking to the instructions it started
  with. In a real case the README was edited after a power cut and 11 of 16 runs failed on
  `resume` with an API error 400. Now each agent the API refuses goes on without that
  thinking, and the run's output says which; what it said, did and stored is kept. Covered by scripted tests only.
- **What goes in a channel is advice, not a check.** The tool checks a post's size
  and the channel's name; nothing stops an agent from posting a finding there
  instead of in the store.

## Safety

Agents get real internet access and run real commands on your machine, inside the
sandbox. Run the escape tests before the first run. What agents do on the internet
leaves from your IP. Web pages can contain text written to mislead an agent: the
sandbox keeps the damage inside the run's folder, and reviewers re-check sources, but
treat a deliverable as checked work, not as proof. Agents can't reach your local
network (`block_lan`, on by default; `--set block_lan=false` turns it off). A folder
you pass with `--data` is mounted read-only for every agent at `/task/data`, so a
large download you already have happens once. If that folder has a `README.md` at its
top, every agent is given it (up to 8,000 characters) in its instructions, so say there
what the folder holds and where.

## License

MIT
