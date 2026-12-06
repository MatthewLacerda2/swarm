"""The merge queue: `make queue` merges cleared pull requests into `main`, spending no tokens.

Without it, whoever merges watches CI, rebases, waits again, merges and
deletes the branch, holding their whole context open the entire time, once
per pull request. However fast CI is, the waiting is the cost, and it
grows with every gate added. So the session that runs the work reads the
diff and puts the `queue` label on the pull request; the queue does
the waiting and the merging, and hands back only what needs somebody, one
line each (`queue: HANDED BACK #N: <reason>`). It is invoked, never a
service: stdlib Python over `gh api` (REST only, `talk.py`) and local `git`.

What it guarantees, and where each guarantee lives:

- **CI really ran on the head commit and passed**: every check the `main`
  ruleset requires (`.github/rulesets/main.json`: `CI ok`, which every `ci.yml`
  job feeds) concluded `success` on the head (`checks.py`). A skipped check is
  not a run (a draft skips it); no run is not green.
- **A fix's regression verdict answers for what the merge closes now**: what a
  pull request closes can change with no push and no CI run, so the
  `regression` job's record of what it judged is compared with the reading at
  merge time, and the job is re-run and waited on when they differ (`owed.py`).
- **The review lane is enforced, not replaced**: a pull request that hits an
  `independent-review` trigger (`tools/review_triggers.py`) merges only with an
  `Independent review` comment naming its head, or a head it is exactly a
  clean rebase of, and carrying the reviewer's verdict (`review.py`).
- **A new `anthropic` SDK was tried against the real API**: a pull request
  that changes the version `uv.lock` resolves merges only with a `Live check`
  comment by a person of the repository naming its head, or a head it is a
  clean rebase of with the same `uv.lock`; it is asked for once CI is green,
  and the hand-back gives the `make live-check` command (`live.py`).
- **What it closes may be closed** (`closing.py`), by its description or by a
  commit message the merge commit keeps: no issue labelled `planning` or
  `human`, no closing keyword aimed at a pull request or at a closed issue,
  and a branch named for an issue names it.
- **Fewest conflicts first, then the label priority in `CLAUDE.md`, then the
  oldest**; nothing starves; a green one never waits on a pending one it does
  not conflict with (`order.py`).
- **A conflict with `main` is rebased in a throwaway worktree** and pushed with
  a lease when clean; otherwise handed back with the paths (and a fork's
  branch, which it cannot push to, is handed back). It never resolves a
  conflict itself (`repo.py`).
- **A red `main` blocks everything but its fix**: while any job of `main`'s
  CI is red by its newest verdict that actually ran (per job: a push run skips
  the jobs whose paths it did not touch; re-run once, in case of a blip), a green pull
  request stays in line unless its branch contains the commit that broke the
  job and its own run ran that job and passed it (`main_gate.py`).
- **The merge is a merge commit**, only while the head is the one judged
  (REST's `sha`, the `--match-head-commit` of `gh pr merge`), and an
  ambiguous 5xx is asked about before anything is concluded (`github.py`).
- **After the merge**: the remote branch is deleted (only once GitHub says
  merged, asked again on later passes when it had not said so yet, and only
  while it still points at the head that merged, by a push with a lease) and
  the coder's worktree is freed, unless it is locked or holds work `main`
  lacks: a commit, a change, or a file git does not have, ignored ones
  included, other than what a gate or an install rebuilds (`aftermath.py`).
- **One queue per clone** (a lock), and a memory that outlives a watch
  (`state.py`).
- **It judges with `main`'s version of its own code, never an older one**: each fetch of `main`
  stops the run when `main` changed a file of the queue's own code (every
  `tools/` module it imported) since the commit it was loaded from, its own
  merges included (`repo.py`). A watch from a clean `main` checkout then
  fast-forwards it and starts again from the new code, its lock and its end
  carried over; it moves no other checkout, and any other run stops with the
  command that brings it up to date (`update.py`).

It never rebases a branch that merges cleanly: the stack is interpreted and
the ruleset does not require an up-to-date branch, so a clean branch merges as
it is, and what two such merges break together is what `main`'s own runs and
the red-`main` rule catch. It merges one pull request per CI run, never a
train of them. It never runs a gate itself: `make check` is the author's,
before the pull request is marked ready. `make mergeable PR=N` asks the same
questions read-only, so a coder can ask them before readying.
"""
