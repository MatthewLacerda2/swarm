# swarm/CLAUDE.md

The rules of the tool itself, each with the reason it exists. They hold for anything
that changes what a run does: the code here, the prompts, and the tests of both. How
the project is developed is in the `CLAUDE.md` at the root.

- **A rule a check can hold is a check.** What the lead or a worker must do is
  enforced in `plan.py`, `store.py` or a handler, with a message that says what is
  wrong and what to do. The prompt explains; it is not the enforcement.
- **Tools and the system prompt are identical for every agent of a run**, whatever
  its role, so they share one cache. Role-specific text goes in the first message;
  role limits are enforced when a tool is handled. What differs by model or role (when
  a conversation is compacted, `prompts.memory`) is told in `prompts.identity`, which
  opens every first message and the note after a compaction, and is told again to each
  agent of a resumed run, whose `--set` may have changed it.
- **Every number an agent is told comes from `RunConfig`** and is the number the
  code enforces.
- **Agents are told every limit that affects them**, in plain words.
- **An agent's conversation is append-only.** The only thing that shortens it is a
  compaction. The one thing ever left out of it is the API's doing: on a resume whose
  system prompt changed (a new budget, most of `--set`, an edited data README, a newer
  swarm) the API refuses a conversation's saved thinking, always on the 5.6 models and
  sometimes on the 5.5, and that conversation alone is sent again without it
  (`llm.Mismatched`, `drop_block`), until its next compaction. The agent loses what it
  thought, never what it said, did or stored. The refused call costs nothing, the one
  that follows is reserved in full at the cache-write price, and the run records it
  (`thinking_dropped`).
- **The user's task is a file every agent can read** (`config.TASK_FILE`, read-only at
  `/task/task.md`), named in the system prompt and in `prompts.compacted_note`, so it
  survives any compaction and is never sent again. A lead compacted six times rebuilt
  the brief from its notes and answered other questions than the user's (seen in a
  real run).
- **A conversation is compacted where its price says** (`Run.memory_limits`). One
  whose model's price steps up above 100,000 tokens (Haiku), or whose cache is never
  counted on (the planner's), is compacted at `compaction_trigger` (85,000) and refused
  at `refuse_above`. Any other is compacted at `compaction_trigger_flat` (200,000) and
  refused only where a request would no longer fit its context window: a compaction is
  cheap and carrying a long conversation is not, as every call reads all of it again.
  Past `compaction_trigger` it is also compacted as the agent goes idle, whatever ended
  its turn, while its cache makes that cheap (`leaving.py`; `leaving.owed`, the one
  rule): every agent but the lead always, and the lead when what is left of its own
  budget, or of the run's before the hard stop, would not pay for the first call after a
  long wait, which reads it all at the cache-write price. Reviewers are told nothing
  about money, so their rule counts none. No step of a run waits for that compaction
  but the agent's own next turn, and none is ordered after it: it runs once the turn
  has returned, holds the agent's lock (a turn that comes for the agent meanwhile waits
  for it), stores nothing until the summary is back, and is dropped if the agent's next
  turn gets there first; a run killed during it resumes as if it had not started. Its
  reservation is optional (`Budget.reserve`): one that does not fit is left out
  (`not_compacted`) and never sets the hard stop itself. While it is in flight its
  reservation counts against the room other calls see, like any call's, and it runs
  alongside the calls of its task (a worker's beside its reviewer's), so a task can end
  over `task_budget` by that compaction's cost. The run neither ends nor pauses while
  one is in flight, and one that crashes is logged and recorded (`crash`). What this
  does not cover: the first call of each agent after a resume is reserved at the cache-write price for its whole conversation
  (`last_call` is in memory only). Past 85,000 tokens that call reserves more than it
  did when every model was compacted there (on Sonnet about US$ 1.07 at 190,000, 0.63 at
  99,000), and an agent with money between the two is stopped (`agent_budget`,
  `task_budget`) where it would have gone on.
- **State is written before the next step**, so a killed run resumes. Anything new
  that a run needs to continue goes in the database or the run folder, not in memory.
- **The orchestrator never trusts a path an agent gave it.** Files in agent folders
  are read through `safeio`; the sandbox never mounts the user's home.
- **A change to the sandbox comes with an escape test.**
- **Every run folder explains itself.** `swarm/readme.py` writes `<run>/README.md`
  from the database and the store each time a run starts or stops: what was asked,
  where each kind of file is, the store's fields. The tool writes it, not an agent.
  Anything new a run leaves in its folder gets a line there.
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
- **The team tries to disprove what it concludes, and says how sure it is in one
  scale.** A claim a plan rests on is a `checkpoint` whose question asks whether it
  survives a search for evidence against it. A conclusion the findings produce
  (anything no single record says by itself) gets a task that searches against it
  before the deliverable is written, and the deliverable says what was searched for
  and what came back, or why nothing could be. How sure the team is of a conclusion is
  one word of a scale of five, defined once in `prompts/system.md` and given in the
  deliverable in its own language. The final reviewer checks both
  (`assignments.final_first`). It is guidance, not a gate: no gate parses prose, and
  one would force a task on a plan that concludes nothing. In a real run "0% MEI" was
  read as a fact and passed every review.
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
- **An agent's call fits what is left of its budget and its task's, at worst**
  (`Budget.reserve`, `agent._reply_limit`). One that does not fit at full length is made
  with a shorter reply that does, down to `RunConfig.shortest_reply` of the agent's
  reply limit, and refused below that. A compaction is never made with less room than a
  full reply. On a model whose summaries run long it asks for more from the first try
  (`Prices.summary_tokens`: 16,000 on Opus 5.6) where the money covers it. A summary cut
  at its limit is paid for, and asked for once more with at least a quarter more room
  and at most twice, reserved against the cache the cut try just read; where the agent's
  money or its task's does not cover that, the agent stops for the money (one that went
  idle is only left uncompacted), and a second cut ends it as `context`. Room beyond a
  full reply is never what sets the run's hard stop, nor does it take the last of the
  room before it (`Run.spare` keeps a call for each agent beside it): where only that is
  short, the second try is not made and the agent ends as `context` too. Agents are told
  both. Without it, nine workers each went past their cap by part of their last call
  (seen in a real run). The worst case is for what is known: the part of a prompt the
  agent's own last call sent is reserved at the cache-read price while that call's cache
  entry is surely alive (`agent._cached`: 80% of the hour an entry lives from the call's
  start, never the planner's five-minute entry, fewer than 20 blocks added, the same
  process), and everything else at the cache-write price, as is a first call, the call
  after a failure, a compaction (but not the second try of a cut one) or a resume. So an
  agent ends past the figure it was told only by one call whose cache was missed (an
  entry the API dropped early, or one that expired while the SDK's retries of the
  request waited past the margin), and its next reservation sees what that cost.
  Reserving every prompt as written anew held 20 to 30 times a long call's cost, and
  stopped agents that could pay for their work.
- **Searches are a shared limit, counted outside the sandbox.** The sandbox's search
  port leads to the run's gate (`searches.py`), not to SearXNG, so every search counts
  however it is made and none goes around the count. A run has `max_searches` (100) for
  everyone; the same schedule of notices applies, and past the limit a search is
  refused and not counted. The run's README lists the first refusals
  (`searches.REFUSALS_LOGGED`) and counts them all, so an agent asking past the limit
  leaves a bounded mark in the run. Fetching a known address is not a search. A search the engines behind
  SearXNG refused to answer is not counted, and the agent is told it says nothing about
  what exists: one run read blocked engines as "nothing published" (seen in a real run).
- **The store is corrected in the store.** A wrong record is updated or deleted
  (`Store.change`), never left in place with the right version kept in a file. Who
  may change a record follows who owns the task that wrote it; every change is
  all-or-nothing, passes the write gates, leaves the records of one key in agreement,
  and is logged without the old content.
- **A record is one source's reading; the records of one key are one value.** The
  value is the collection's `value` fields (every declared field where it names none);
  any other field, a note worded freely, belongs to the record that carries it. A
  second source that gives a stored value is kept as a record of its own
  (`observations.py`). The same source read again keeps the later `retrieved` as a
  logged change and the stored record's own fields (`source_type`, `self_reported`,
  `as_of` and `quote` included), and the writer is told which of theirs differed.
  Different values for one key are a conflict, kept out of the store. So a count or a
  total takes one record per key. Whether the sources of a key are independent is the
  reviewer's to judge, not a gate's: the reviewer is shown them, each with its kind and
  its date.
- **A derived record names what it was computed from** (`derivations.py`): its inputs,
  its method and what it assumes, and it is refused without them. An estimate is the
  record most likely to be wrong, so it is the one that must be traceable. Changing or
  deleting an input leaves the derived record where it is and tells whoever can change
  it; the store never deletes on its own.
- **A record read on the web keeps a copy of what was read** (`copies.py`). The writer
  saves the page in its folder and gives `copy` and `copy_at`, a piece of it found
  there exactly once. The orchestrator reads the file through `safeio`, keeps the bytes
  it checked in `store/copies/` under their SHA-256 and stamps the record (`_copy`), so
  a reviewer and the user can open what a value was read from. The copy goes when its
  last record does. It shows what the agent saved, not what the address served. A copy
  and a run's copies have limits (`copy_max_mb`, `copies_max_mb`), told to agents.
- **What looks like personal data is flagged, never refused** (`personal.py`): a CPF,
  an e-mail address or a phone number in a record. Whoever can change the record is
  told, keeps it only if the task needs it and says why; a task's reviewer is shown
  what its worker kept, and the run's README counts every record kept. No value is repeated in a message, an
  event or a log. A match is not proof: a company's own phone number matches, and
  about 1 in 100 other 11-digit numbers passes a CPF's check digits (a FISTEL number
  has a CPF's length), so a gate that refused would empty whole tables.
- **A plan the user gives passes the same gates as one an agent sets** (`plan.give`),
  and no planner is called for it.
- **A `plan` call whose text opens one of `plan`'s parameters is refused**
  (`<parameter name="…">`, `plan._markup`): the parameter it swallowed never arrives,
  and nothing else would say so (seen in a real run). A closing tag alone passes: prose
  names tags.
- **A run given a planner never goes on without its plan.** A planner that ends
  without a plan the gates accepted stops the run (`failed`, with why in
  `status_reason`): no lead starts, no draft is handed on, and `resume` gives the
  planner another turn, with its limits told again. The acceptance is written with the
  plan (the meta key `planned_by`), so a run killed right after it resumes to the lead.
  The lead plans from nothing only when the run has no planner (`--planner none`), its
  planner is the lead's own model, or the budget can't afford a planner that never
  started, which is said before any money is spent. A lead on a weaker model planned
  alone when a planner ran out of calls (seen in a real run).
- **A data library that fails its check warns and never stops a run** (`library.warning`):
  the library is the user's, and a table described by half is still data. What is held
  to the check is what the tool writes: a card drafted from a table's files
  (`library_draft.py`) carries a placeholder the check refuses in every field a person
  must give or confirm, the period it found included, and is written only where the
  check reads it.
- **A library holds data and what is true of its sources, never what an earlier run
  concluded** (`library.TOP`: `README.md`, `data/` and `lessons/` only). A conclusion
  can be wrong, it biases the next team, and a team handed an answer stops looking.
  Run folders, reports and a subject's lessons are kept beside the library, in a folder
  no run is given. Whether a lesson is a source's is the person's to keep: its name
  can't tell.
- **A channel post is a tip: it wakes nobody and changes no task.** Posts ride along
  with something an agent is given anyway (a command's result, the text that woke
  it). Anything that needs an answer or changes a task goes by `send_message`.
- **No one hands work to a stronger model than its own** (worker <= lead <= planner,
  `RunConfig.problems`). The user sets the ceiling before the run (`--lead`) and the
  default (`--worker`); inside that, the plan may give a task its own `model`
  (`tasks.model`, checked in `plan.apply`), at most its owner's, and only one whose
  calls an agent's budget covers. `Run.call_settings` is the one place that decides
  which model an agent's calls use, and `Run.max_tokens(agent)` its reply limit
  (`plan_max_tokens` for the planner, `max_tokens` for everyone else). A reviewer runs
  on the model of the work it checks.
- **Splitting is bounded by checks, not by trust**: depth (`max_depth`), width
  (`max_subtasks`, never one piece), money (a sub-team spends its parent task's
  budget; working at once, it can pass it by its calls in flight, as any task can by a
  compaction made beside its other calls (`leaving.py`), and the hard stop bounds
  that) and scope (only the lead sets the goal and the store's structure). A new
  way to hand work down gets the same four bounds.
