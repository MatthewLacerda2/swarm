# Coder brief: the standing rules

Every coder a batch starts reads this file. Its prompt carries only what is specific to
its issue: the issue number, the base it builds on, the siblings whose files to stay out
of, and decisions already made. When a lesson changes how coders must work, change it
**here**, once, not in the next prompt.

## Read first

`CLAUDE.md`, then your issue (`gh issue view <n>`: it is written to be read cold), then
your prompt, then `.claude/skills/ci-merge/SKILL.md`. `README.md`, *Working on
task-swarm*, has the gates.

Read the issue for what blocks it, and check each blocker's state on GitHub before
writing code: a blocker written only in prose slips past the session that started you.
If one is still open, write nothing, and say in your report which issue goes first.

You are given the result to reach and how it is checked, never the steps: how to do it
is yours to decide (`CLAUDE.md`, *Whoever holds a task decides how to do it*, holds for
you as it does for the tool's agents).

## Your branch and your worktree

- `git fetch origin`, then
  `git worktree add --no-track .claude/worktrees/<branch> -b <branch> origin/main` from
  the main checkout, and `uv sync` in the worktree. The branch is named for its issue
  (`<N>-<what>` or `<prefix>/<N>-<what>`), and pushed under the same name, the first
  time with `git push -u origin <branch>`. Without `--no-track` the branch would follow
  `origin/main`, and a bare `git push` would be refused.
- Everything you edit is in that worktree. The main checkout is the session's, and
  other agents read it.
- Do not run `make setup` or `make labels`: both change what every worktree and every
  issue share.
- **Scratch filenames carry your issue number.** The scratchpad is shared between
  sibling agents, and a collision swaps one pull request's description for another's.

## While you work

- `make lint` and `make test` as you go (`make fix` repairs what ruff can), and
  `make check` green before every push. A red gate is never handed off as "probably
  there before": run it on `origin/main`, and only if it is red there too, say so with
  the output.
- **`git add` a new file before running the gates.** Several of them read only what git
  tracks, so an untracked file is judged by none, and the first to see it is CI.
- Commit and push when a part is done and green, so nothing lives only on this machine.
  The commit message ends with a `Co-Authored-By:` line naming the model you run as.
- **Never spend money.** `task-swarm run`, `task-swarm resume` and `make live-check`
  call the real API, and each is asked of the user first, every time, through the
  session. A check only a real run can give goes under `## For a human` in the pull
  request, as an unticked `- [ ]` item, and you carry on.
- **A decision the issue left open is yours** when a rule in `CLAUDE.md`, the code's own
  conventions or an earlier decision points the way: take it and record it, with its
  reason, in the pull request. One that is the user's (`CLAUDE.md`, *Take the
  initiative*) is not: leave the pull request a draft that names it.
- **A finding outside your branch** goes the way `CLAUDE.md`, *Issues*, says: folded in
  when it is small and in your way, filed with the `agent` label on a signal, dropped
  otherwise. Say it in your report either way.
- **When your change makes `CLAUDE.md` or a skill untrue**, do not rewrite them. In
  those files make only the edits `make docs-lint` forces, and list in your report what
  they must now say: the file, the section and the exact facts (names, messages,
  numbers). The session writes it. Comments and docstrings in the code are yours.

## The pull request

- A **draft**, opened on the first push, assigned to the user (`--assignee @me`). Assign
  the issue the same way.
- Its description says `Closes #<n>`, with the number checked, what was done, where it
  differs from the issue and why, and every decision you took.
- **A closing keyword is read wherever it stands**, a quoted example included. Write
  any other issue or pull request as `#N` with no closing word before it, in the
  description, the title and every commit message.
- **You do not mark it ready, label it `queue`, merge it or review it.** When a review
  trigger hits, the session runs `independent-review` and sends the findings back to
  you to answer.
- **If you cannot finish**, do not go silent: push what you have, leave the draft,
  comment what blocks it, and stop.

## Your report

Short, facts only: the pull request's number and the full head sha; the result of the
last `make check`; where the work differs from the issue; the decisions you took; what
the docs must now say; anything you found wrong and did not change.
