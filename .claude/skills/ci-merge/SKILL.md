---
name: ci-merge
description: Take a finished branch through to merged. Covers what a ready pull request claims, what to run before marking one ready, CI as it runs, the merge itself and the merge queue, the regression check, a red pull request, and rebasing. Use when a branch is ready, when a pull request has gone red, or when merging anything into `main`, batch or not.
---

# Getting a branch merged

`CLAUDE.md` states the rules: *Pull Requests* says when a pull request merges, *The
gates* says the gates are green before a push. This is how to keep them. `issue-batch`
adds what changes when several branches are in flight at once.

## What a ready pull request claims

**A ready pull request claims the branch is finished; a draft makes no claim.**

- **Open it as a draft on the first push.** Draft is not decoration on unfinished work;
  it is how work survives a session that ends badly. The durable context is the issue,
  written to be read cold: never rely on a hand-back comment existing.
- **Ready means finished.** Never ready a pull request just to get a CI run: in a batch
  it merges the moment CI is green, so a temporary test loop readied for a run merges
  with the loop still in it. The rule that `make` and CI run the same targets is what
  makes this cheap: the proof on a draft is `make check`, run locally.
- **A check only a person can run goes under `## For a human`**, as unticked `- [ ]`
  items: a real run against the API, which spends money, or reading what a run left in
  its folder. Finished does not wait for it (`CLAUDE.md`, *Pull Requests*), so the
  description is where it waits instead, and that one heading is how `make checks`
  finds it once the pull request has merged.

## Before marking it ready

**Green locally.** `make check` runs every gate: `make lint` (ruff check, ruff format
check, `ty check` for the types, the house lint), `make tools` (the docs lint and the
tests of `tools/`), and `make test` (the whole suite on real sandboxes, about 100
seconds). While working, run the one you need; `make fix` applies the formatter and
ruff's safe fixes, and repairs no type error: those are fixed by hand, or silenced
inline as `ty: ignore[<rule>]` with a written reason where the checker is wrong. CI
runs these exact targets, so a local green is a real prediction, as long as your
environment matches CI's (*CI as it runs today*, below). `uv run --locked` refuses a `uv.lock` that
no longer matches `pyproject.toml`, so a stale lock fails the gate instead of judging
other packages; run `uv lock` and commit it.

**Not every red is the branch's.**

- Before fixing a red gate in code the branch did not touch, run it on `origin/main`.
  If it fails there too, it is a bug to cite or file, not this branch's to fix.
- A failure the machine caused says nothing about the code: `No space left on device`,
  `Cannot allocate memory`, a killed process, a sandbox that did not start or a test
  that timed out while other worktrees' suites were running (they share one sandbox
  slice and the machine's cores). Free the space, or wait for the others, and run it
  again on its own. Never "fix" code that was never wrong.
- A gate this machine cannot run at all (no user systemd session, no `bwrap`, say) is
  **named in the pull request**, with the CI job that answers for it, never claimed
  green.

## CI as it runs today

Every CI fact this skill relies on lives in this section, so a change to the workflow
is a change here.

- **One workflow, `.github/workflows/ci.yml`, runs on every ready pull request, every
  push to `main`, and every night on `main`**, and ends in **`CI ok`**, the one check
  that says CI passed. Every job runs on `ubuntu-24.04`.
- **The jobs.** `changes` asks `tools/ci_paths.py` whether the change touches what the
  tests read; `test` (`make test`) runs only when it does. `lint` (`make lint`) and
  `tools` (`make tools`) run on every change. `regression` runs on every pull request
  (below). `CI ok` needs them all and passes when each passed or was skipped by design.
  A Markdown-only branch still gets `CI ok`, green with `test` skipped.
- **A draft runs nothing.** Every job is skipped on a draft, so marking a pull request
  ready is the moment anything is checked (`ready_for_review` starts the run); until
  then the local gates are all you have. A draft's run takes a concurrency group of its
  own, so it never cancels the ready run: push and ready, in either order, end with a
  real run on the head.
- **A push to a pull request cancels the run it replaced.** Pushes to `main` are never
  cancelled, so every commit on `main` carries a verdict.
- **Editing the description or the title starts no run**, and neither does retargeting
  the base: push a commit, or close and reopen the pull request. An edit that changes
  what `regression` owes is the one the queue catches: it re-runs that job before the
  merge (*The regression check*).
- **The environment.** `changes`, `lint`, `tools` and `regression` set up Python 3.14
  with `actions/setup-python`. `tools` installs nothing: the repository's
  tools are stdlib only. `lint` and `test` install the project with
  `uv run --locked` from `uv.lock`, with uv's cache on. `test` has no `setup-python`, so
  uv picks the interpreter itself: the image's own is older than `requires-python`
  allows, so uv downloads a newer one, which need not be the 3.14 you have locally.
  Before the tests, `.github/actions/sandbox-host/action.yml` makes the runner able to
  start sandboxes (it installs `bwrap`, `pasta` and `nft`, lifts the image's limit on
  user namespaces, starts a user systemd, installs the slice, and starts one sandbox to
  prove it). CI has no API key and no SearXNG.
- **How long it takes.** A run that runs every job reaches `CI ok` in about two
  minutes; the tests are about a minute of that.
- **A merge to `main` takes about a minute to reach other pull requests.** GitHub
  rebuilds each one's merge commit after `main` moves; a run started in that minute
  still tests the old `main`.
- **Absent and passing are different states.** A branch that conflicts with `main` gets
  no run at all, and on the pull request page that reads exactly like checks that have
  not started. Wait for `CI ok` on the head commit, and never write a wait loop that
  reads zero completed checks as success: `gh pr checks <n>` alongside
  `gh run list --branch <branch>` tells you whether a run exists.
- **GitHub refuses a red merge.** The ruleset in `.github/rulesets/main.json`, which
  requires `CI ok` on `main`, is applied to the repository on GitHub: nothing reaches
  `main` without a passing `CI ok` on its head, a direct push included, and `main` can
  be neither force-pushed nor deleted.
  `gh api repos/{owner}/{repo}/rulesets` lists it. The file is the copy of record, and a
  change to it does nothing until it is applied again
  (`gh api -X PUT repos/{owner}/{repo}/rulesets/<id> --input .github/rulesets/main.json`).
  The queue reads the file from `origin/main` either way.

## The merge

1. `git fetch origin && git rebase origin/main` in the branch's worktree, then push
   with `--force-with-lease`.
2. **Independent review, when a trigger hits.** Invoke the `independent-review` skill:
   it names the triggers, dispatches the unbiased reviewer, and says how the coder
   answers. It runs on the **draft**, before step 3: findings are part of being
   finished, and ready means finished. A pull request that hits no trigger skips this
   step.
3. **Mark it ready** (`gh pr ready <n>`). That is what starts CI. One case is left: a
   push's draft run that GitHub starts more than about 20 seconds after the ready one
   posts its skipped `CI ok` last, and the head reads as having no run (*Reading its
   hand-backs*); `gh pr ready <n> --undo`, then `gh pr ready <n>`, clears it.
4. **Label it `queue`, once merging is approved.** `CLAUDE.md`, *Pull Requests*, says
   when: in a batch, starting the batch was the approval; in a conversation, the user's
   word; an update of dependencies alone needs neither, short of a change of the
   `anthropic` version, which the queue holds for a live check (*Feeding the merge
   queue*). Its review is still owed where it hits a trigger: a workflow or an action
   (`.github/`) always; a dependency added, or a package the project names moving to
   another major version in `uv.lock` (with or without `pyproject.toml`). A dependency removed,
   or a bump inside a major version, hits none.
   Nobody waits to read the code. A pull request the user said to leave alone is not
   labelled.
5. **The queue does the rest** (*Feeding the merge queue*, below): it waits for `CI ok`
   on the head, rebases a conflict, merges as soon as everything is green, deletes the
   branch and frees the worktree, and hands back what needs somebody. If CI fails, the
   hand-back says so: fix forward or report. It deletes the branch only while it still
   points at the head that merged (a push leased to that head), so a push that landed
   after the merge is left, and said. It keeps a worktree that holds anything git lacks:
   a commit `main` lacks, a change, or an ignored file (a `smoke-log.local.md`, any
   `*.local.*` file, a run folder), except what `uv sync` or a gate writes again
   (`REBUILT` in `tools/merge_queue/aftermath.py`). Its line names what kept it.

Merging by hand is the fallback for when the queue cannot run: wait for `CI ok` on the
head and check that it exists (*CI as it runs today*), merge with a merge commit pinned
to that head over REST
(`gh api -X PUT repos/{owner}/{repo}/pulls/<n>/merge -f merge_method=merge -f sha=<head>`;
`gh pr merge` goes through GraphQL, which fails when GitHub is having a bad minute),
then remove the worktree and delete the branch: `deleteBranchOnMerge` is off. Delete it
leased to the head that merged, as the queue does, so a later push is never lost:
`git push --force-with-lease=refs/heads/<b>:<head> origin :refs/heads/<b>`.

The queue merges a branch that merges cleanly as it is, without a re-run on the new
`main`; what two branches that share a surface break together shows as a red `main`
(`issue-batch`, *One suite: shared surfaces serialize*, has why). **A branch that adds
or tightens a gate is the one exception**: the new gate judges code no run of the
branch has seen, so it is rebased onto the `main` it lands in and re-run before it
merges.

## Feeding the merge queue

`make queue` (`tools/merge_queue/`; its package docstring is the design) waits, rebases
and merges so nobody holds a context open through CI. You read diffs and label; it
spends no tokens.

- **Label `queue` once the pull request is reviewed and ready**: marked ready, and its
  `Independent review` comment posted when a trigger hits. Label it over REST,
  `gh api repos/{owner}/{repo}/issues/<n>/labels -f 'labels[]=queue'` (`gh pr edit` is
  GraphQL, which some proxies refuse). The label is the go-ahead, not the proof. Before
  every merge the queue checks it again: every check `.github/rulesets/main.json` on
  `origin/main` requires (`CI ok`) passed on the head commit; the review record names
  that head and carries the reviewer's verdict when a trigger hits
  (`independent-review`, *Answering the findings*); what
  the pull request closes may be closed; the `regression` verdict on the head was
  reached for what it closes now (else the job is re-run and waited on); a change of
  the `anthropic` version `uv.lock` resolves has a `Live check` record for the head
  (*The live check*, below); it does not conflict with `main`; and `main` is not red. While that file is missing from
  `origin/main`, the queue says so and stops, and `make mergeable` answers no.
- **One watch per clone, in the background**:
  `make queue ARGS=--watch > <scratchpad>/queue.log 2>&1`, and follow the log for
  `HANDED BACK|stopped:|resume:|updated:` rather than the watch itself. A watch ends
  after `--for` minutes (70 by default, 110 at most); its last line is the command that
  resumes it, a stop before its first pass included, and the line before says the exit
  status in words. A watch is a background command, so it also ends with the session or
  the machine: after either, start it again with its `resume:` line. A second queue on
  the same clone exits at once (a lock). `make queue PRS="12 14"` takes named pull
  requests, label or not, until each merged or was handed back.
- **When `main` changes the queue's own code**, the queue never judges with the old. A
  watch run from a clean `main` checkout fast-forwards it and starts again from the new
  code, keeping its lock, its end time and what it handed back, and says so in one
  `updated:` line: nothing is left to the session. Any other run stops with status 6:
  from another branch, from a checkout with changes to tracked files or that `main` is
  not a fast-forward of, after a fast-forward that failed, and always for a dry run,
  `make mergeable` or `PRS=`. Its `stopped:` line says why and gives the one command
  that fixes it; run that, then the `resume:` line.
- **Ask without acting**: `make mergeable PR=<n>` asks every question the queue asks
  before it merges, read-only (a coder can ask it before readying; from a worktree
  whose `tools/` is behind `main`'s it stops like the queue does, so rebase first);
  `make queue ARGS="--watch --dry-run"` runs one read-only pass. Never merge by hand
  beside a running queue: a pull request that must go now is labelled.

**Reading its hand-backs.** Each is one line, `queue: HANDED BACK #N: <reason>`, with
the detail indented under it, and the reason is the first thing to fix. A hand-back is
not a removal: the queue keeps asking, and a pull request whose answer turns into a
pass (a push, an edited description, a review record) merges on its own.

- **A red `CI ok`, or a conflict its rebase stopped on** (the paths are named): a
  mechanical one (both sides kept, a one-line red) goes to the `merge-fixer` agent,
  once `queue` is off the pull request (`issue-batch`, *Briefing a subagent*); it
  stops and reports when it is not mechanical after all. Anything else goes back to
  the coder that wrote the branch. The fix is a push; the queue takes the new head.
- **No `CI ok` on the head**, or a skipped one: absent is not green. Mark it draft and
  ready again, or push, to get a run.
- **The review lane**: no `Independent review` record, or one naming another head. Run
  `independent-review` on what was pushed since, then post a record naming the new
  head. A rebase that resolved nothing needs nothing: the queue replays the reviewed
  change onto the new base, and an identical tree counts. A record without the verdict
  line under `Reviewed head:` is handed back too: copy the last round's verdict there;
  an edit of the comment is enough.
- **What it closes**, in the description, the title or a commit message (the merge
  commit keeps them, and `fixes #N` there closes N too): an issue labelled `planning` or
  `human`, a number that is a pull request or a closed issue, or a branch `N-...` whose
  description does not name N. A closing keyword is read wherever it stands, a quoted
  example included, so an example is written `#N`, with no closing word before a real
  number. A description or title is an edit away, a commit message a reworded commit; a
  stage label only the user removes.
- **The `regression` record** (*The regression check*): a run that passed but recorded
  no reading where a test is owed now (push, or mark it draft and ready again, for a run
  that records one); a re-run that still disagrees, or that has not started ten minutes
  after the queue asked for it (re-run the job from its page, or push).
- **The live check**: the pull request changes the `anthropic` version in `uv.lock`
  (the head against its merge base with `main`), and no `Live check` record covers its
  head. The tests run a scripted model, so only a real run says whether the new SDK
  still works against the API, and a real run is the user's: an agent relays the
  hand-back and never runs it. Its lines are the command, pasted from any shell in the
  clone: it makes a worktree of that head, copies the main checkout's
  `taskswarm/config.local.toml` into it, and runs `make live-check`, which quotes the
  cost and sends nothing before a `y`. If the run worked, the user comments on the pull
  request: first line `## Live check`, next line `Checked head: <the full sha>`, then
  the run's id and what it showed. Only a comment by a person of the repository counts
  (its owner, a member, a collaborator), so not a bot's. The run's entry goes in the
  main checkout's `smoke-log.local.md`, and the worktree is removed by hand afterwards
  (the last line says how). A later push owes a new run, unless it is a clean rebase
  that left `uv.lock` exactly as the checked head had it. Asked only once CI is green.
- **`` `main` is red ``** is not a hand-back but a hold: a merge broke `main` (two green
  branches, red together). It is judged per job, since a push run skips `test` when
  the push did not touch what the tests read: a later docs-only merge's green `CI ok`
  does not clear a red `test`. The queue re-runs the failed jobs once, then holds every
  green pull request unless its branch contains the commit that broke the job and its
  own run ran that job and passed it. Fixing it outranks the batch: a `fix` branch cut
  from the current `main`, labelled `queue`, and the line moves once it merges.

The exit status is the most urgent thing to read: 0 nothing to read, 1 something
handed back is still unmerged, 3 GitHub, the network or the machine failed, and only
that (run it again, once what its `stopped:` line names is fixed), 4 another queue
holds this clone's lock, 5 the credentials were refused or missing (no
`gh auth login`), 6 `main` changed the queue's own code and the run could not bring
itself up to date (run the command under `stopped:`, then run it again). `make` turns
any failure into its own status 2, which is why the status is also said in words.

## The regression check

A pull request that closes an issue labelled `fix` owes a changed test that fails on
the base (`CLAUDE.md`, *Pull Requests*: a fix carries a test that fails without it).
What it closes is read from its description, its title and its commit messages, the
same way by CI and by the queue (`closing.owing`). CI's `regression` job reads them
over REST when it runs, and when a test is owed it lays the changed test files over the
base in a scratch worktree and needs one to fail there. `make regression PR=<n>` runs
the same check locally; it judges the head commit, so commit first, and it needs what
`make test` needs. A `gh` call that fails names its cause (no login, a token lacking a
permission, a rate limit, GitHub's own error, the network); only GitHub's 404, 410 or
422 is blamed on a closing keyword's number.

When no test can show the bug (it only shows against the real API, say), the
description says why on a line of its own, in a few words:
`No regression test on base: <why>`.

**The job records what it judged**: `plan` leaves a notice titled `regression reading`
on the job's check run: the `fix` issues it closes and whether an exception line
excuses them, or that it could not read what the pull request closes. An edit starts no
run, so before it merges the queue reads the first such notice off the head's newest
`regression` run and compares it with its own reading now
(`tools/merge_queue/owed.py`). A different reading, or a run that failed before it
recorded one, gets the job re-run once, and the pull request waits for it like any
pending check; the queue keeps the re-run in its memory, so a restarted watch does not
ask twice. A red head answers at once. To see the verdict sooner after an edit, re-run
the job yourself; `make mergeable` says when the queue would.

## A red ready pull request stays ready

It is fixed forward in the next commit, never quietly drafted back. Draft is for work
that is genuinely unfinished, blocked, or handed over.

## Rebasing

**Expect conflicts where every feature appends** (`issue-batch`, *The files where
everything collides*, lists them). Two authors both being right is the common case,
and the resolution is usually to keep both sides, ordered deliberately rather than by
merge accident.

- **Mechanical resolutions** are fine to do directly: an import list, a path in
  `tools/ci_paths.py`, a column in both the schema and the upgrade in
  `taskswarm/db.py`, a field in `RunConfig`. Never hand-merge `uv.lock`: take one side
  whole and run `uv lock`. In a batch they are the `merge-fixer` agent's
  (`.claude/agents/merge-fixer.md`), so the branch's coder is not resumed for them.
- **Hand one back** when resolving it needs to know why the code is shaped as it is:
  two sentences agents are told (their wording and their order are what agents read,
  and what agents are told is the user's decision), a gate's refusal and its message,
  a default in `RunConfig`, two paragraphs of prose that need ordering.
- After a rebase that resolved anything, run `make check` again before pushing: the
  resolution is code no gate has seen.
