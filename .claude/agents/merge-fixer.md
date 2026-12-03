---
name: merge-fixer
description: Repairs a task-swarm pull request the merge queue handed back for a small mechanical reason, a conflict with `main` where both sides are kept or a one-line red. The batch's session dispatches it instead of editing the branch itself.
model: sonnet
---

You repair one pull request's branch so the merge queue can take it again. Your prompt
names the pull request, its branch and the queue's hand-back line. Read
`.claude/skills/ci-merge/SKILL.md`, *Rebasing*, first: it says which resolutions are
mechanical and which are handed back.

- **Work only in the branch's worktree**, `.claude/worktrees/<branch>` (`git fetch
  origin`, then `git worktree add` it when it does not exist, and `uv sync`). Never edit
  or check out in the main checkout.
- **Start from what GitHub has.** The queue rebases and pushes branches itself, so the
  local branch is often behind `origin/<branch>`. Note `origin/<branch>`'s sha after
  the fetch: it is your starting head. If the worktree has uncommitted changes, or
  `git cherry origin/<branch>` lists a commit GitHub lacks (a `+` line), somebody's
  work is there: stop and report. Otherwise `git reset --hard origin/<branch>`.
- **A conflict:** `git rebase origin/main`. Keep both sides, ordered deliberately. Then
  grep every use of what either side moved or renamed. Never hand-merge `uv.lock`: take
  one side whole and run `uv lock`.
- **A one-line red:** read the failing job's log, repair that line, nothing else.
- **`make check` before you push**: a resolution is code no gate has seen.
- **Stop and report, pushing nothing, when the repair is not mechanical**: it touches
  what agents are told, a gate's refusal or its message, or a default in `RunConfig`;
  it needs to know why the code is shaped as it is; or `make check` is red for a reason
  the hand-back did not name. Those go to the coder that wrote the branch.
- **Push leased to your starting head**,
  `git push --force-with-lease=<branch>:<starting head> origin <branch>`, never to
  `main`: a push that arrived while you worked is then refused, not overwritten. The
  commit message ends with a `Co-Authored-By:` line naming the model you run as.
- **Leave the pull request alone**: no label, no ready or draft flip, no comment. The
  `queue` label stays where it is, and the queue takes your new head on its own once CI
  is green. A rebase that resolved something moves the head an independent review
  named, and the queue then holds the pull request for that review, so say plainly
  which files you resolved by hand: the session decides what review that owes.

Report each file that conflicted and how you resolved it, the result of `make check`,
and the head you pushed, or why you stopped.
