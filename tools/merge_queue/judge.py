"""Where one pull request stands: the questions the queue and `make mergeable` ask.

[`Judge.assess`] asks them in the order a fix is cheapest to make, so a
hand-back names the first thing to do:

1. **open, ready, into `main`**;
2. **what it closes may be closed** (`closing.py`), a description edit away;
3. **the review lane** (`review.py`): a pull request that hits a trigger
   (`tools/review_triggers.py`) has an `Independent review` record for its head,
   carrying the reviewer's verdict;
4. **no conflict with `main`**: a conflicting branch gets no CI run at all, so
   this comes before CI. The queue then rebases it (`queue.Queue.rebase`);
5. **CI passed on the head** (`checks.head`), and its `regression` verdict
   answers for what the merge closes now (`owed.py`): one that does not is
   re-run, and waited on like any pending check;
6. **the live check** (`live.py`): a pull request that changes the `anthropic`
   SDK's version in `uv.lock` has a `Live check` record for its head. It comes
   after CI because it costs money and a person: it is asked for only on the
   head that would otherwise merge;
7. **`main` is not red**, or the branch carries the fix (`main_gate.py`).

It decides and says nothing: the queue speaks. The one thing it does is ask
GitHub to re-run a stale `regression` job, which a dry run only says it would.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from tools import regression_owed, review_triggers
from tools.merge_queue import checks, closing, github, live, owed, repo, review, talk
from tools.merge_queue.main_gate import MainGate

DRAFT, HANDED, CONFLICT, PENDING, HELD, GREEN = (
    "draft",
    "handed back",
    "conflict",
    "pending",
    "held",
    "green",
)


class Judge:
    def __init__(self, hub: github.GitHub, clone: repo.Clone, gate: MainGate) -> None:
        self.hub, self.clone, self.gate = hub, clone, gate
        self.labels: dict[int, list[str]] = {}  # the pull request's and its issues'
        self.reviewed: set[str] = set()  # heads whose review record was found
        self.checked: set[str] = set()  # heads that owe no live check, or have its record
        self.commits: dict[str, list[str]] = {}  # each head's commit messages
        self.readings: dict[int, str] = {}  # what each closes, as `regression` reads it
        self.said: dict[int, str | None] = {}  # what each settled `regression` run recorded

    def closing(self, pull: dict) -> list[str]:
        """Why what it closes may not be closed; empty when it may. Keeps the
        labels of the pull request and of the issues it closes, for the order."""
        repo_name = self.hub.repo
        numbers, in_commits = closing.closed(
            pull, self.hub.merge_settings(), self.messages(pull), repo_name
        )
        owing = closing.owing(pull, self.messages(pull), repo_name)
        read = {number: self.hub.issue(number) for number in sorted({*numbers, *owing})}
        closed = {number: read[number] for number in numbers}
        self.labels[pull["number"]] = [
            *pull.get("labels", []),
            *(label for item in closed.values() for label in closing.labels(item)),
        ]
        fixed = regression_owed.fixes({number: read[number] for number in owing})
        self.readings[pull["number"]] = regression_owed.reading(fixed, pull["body"])
        refused = closing.refusal(closed, in_commits)
        if refused or not self.named_for_an_issue(pull["branch"]):
            return refused
        return closing.unnamed(pull["branch"], pull["body"], repo_name)

    def named_for_an_issue(self, branch: str) -> bool:
        """Whether the branch's leading number is an existing issue's: `fix/404-page`
        names no issue when there is no issue #404."""
        number = closing.issue_of(branch)
        if number is None:
            return False
        try:
            return "pull_request" not in self.hub.issue(number)
        except talk.Refused:  # a 404: no such issue
            return False

    def messages(self, pull: dict) -> list[str]:
        """The branch's commit messages, asked once per head."""
        if pull["head"] not in self.commits:
            self.commits[pull["head"]] = self.hub.commit_messages(pull["number"])
        return self.commits[pull["head"]]

    def triggers(self, pull: dict) -> list[str]:
        head = pull["head"]
        paths = self.clone.changed(head)
        labels = self.labels.get(pull["number"], pull.get("labels", []))
        quiet = review_triggers.ungated(paths, lambda path: self.sides(head, path))
        return review_triggers.hits(paths, pull.get("additions", 0), labels, quiet)

    def sides(self, head: str, path: str) -> tuple[str | None, str | None]:
        """`path` at `head`'s merge base with `main` and at `head`."""
        return self.clone.file(self.clone.base(head), path), self.clone.file(head, path)

    def review(self, pull: dict) -> list[str]:
        """Why its review lane is not satisfied; empty when it is (or it has none)."""
        head = pull["head"]
        if head in self.reviewed:
            return []
        hits = self.triggers(pull)
        if not hits:
            return []
        coders = {pull.get("author", ""), *pull.get("assignees", [])} - {""}
        found = review.records(self.hub.comments(pull["number"]), coders)
        ok, why = review.stands(
            found,
            head,
            lambda sha: self.clone.covers(sha, head),
            lambda: self.clone.since(*review.TOLD),
        )
        if ok:
            self.reviewed.add(head)
            return []
        return [*why, *(f"trigger: {hit}" for hit in hits)]

    def live_check(self, pull: dict) -> list[str]:
        """Why its live check is owed; empty when the SDK did not move or a
        person's `Live check` record covers the head."""
        head = pull["head"]
        if head in self.checked:
            return []
        moved = None
        if live.LOCK in self.clone.changed(head):
            base = self.clone.base(head)
            moved = live.change(self.clone.file(base, live.LOCK), self.clone.file(head, live.LOCK))
        if moved is not None:
            named = live.records(self.hub.comments(pull["number"]))
            ok, why = live.verdict(moved, named, pull["number"], head, self.same_lock(head))
            if not ok:
                return why
        self.checked.add(head)
        return []

    def same_lock(self, head: str) -> Callable[[str], bool]:
        """Whether an older head's live check counts for `head`: a rebase that
        resolved nothing, and `uv.lock` exactly as that head had it."""

        def counts(sha: str) -> bool:
            covers = self.clone.covers(sha, head)  # fetches `sha` when missing
            return covers and self.clone.file(sha, live.LOCK) == self.clone.file(head, live.LOCK)

        return counts

    def regression_verdict(
        self, pull: dict, runs: list[dict], red: bool
    ) -> tuple[str, list[str]] | None:
        """`None` when the head's `regression` verdict answers for what it
        closes now (`owed.stands`); else PENDING or HANDED, and why. A stale
        verdict is re-run once per reading (a dry run says it would)."""
        head, found = pull["head"], checks.mine(owed.JOB, runs)
        newest = found[-1] if found else {}
        at = datetime.now(UTC)
        said = self.said.get(newest.get("id"))
        if newest.get("status") == "completed" and newest["id"] not in self.said:
            said = owed.recorded(self.hub.annotations(newest["id"]))
            # Kept once found, or once settled: the notice may land a moment after the run.
            if said is not None or not checks.stirring(newest, at):
                self.said[newest["id"]] = said
        now = self.readings.get(pull["number"], owed.NOTHING)
        memory = self.gate.memory.asked
        asked = owed.Asked.kept(memory.get(str(pull["number"])), head)
        answer = owed.stands(now, found, said, asked, red, at)
        if answer is None:
            return None
        action, lines = answer
        if action == owed.HAND:
            return HANDED, lines
        if action == owed.RERUN and self.gate.dry:
            return PENDING, [*lines, "The queue would re-run the `regression` job and wait for it."]
        if action == owed.RERUN:
            if self.hub.pull(pull["number"])["head"] != head:
                # A re-run of an old head would cancel the new head's run.
                return PENDING, ["its head moved; judged again next pass."]
            refused = self.hub.rerun_job(newest["id"])
            if refused and red:
                return None  # the red is the answer; the re-run can wait for it
            if refused:
                return HANDED, [*lines, f"The `regression` job could not be re-run: {refused}"]
            stamp = at.isoformat(timespec="seconds")
            entry = {"head": head, "reading": now, "run": newest["id"], "at": stamp}
            memory[str(pull["number"])] = entry
            lines = [*lines, "Re-ran the `regression` job; waiting for it."]
        return PENDING, lines

    def assess(self, pull: dict, waited: float) -> tuple[str, list[str]]:
        """Where it stands: DRAFT, HANDED, CONFLICT, PENDING, HELD or GREEN, and why.

        `waited` is how long the queue has watched this head, in seconds.
        """
        if pull["state"] != "open":
            return HANDED, [f"it is {pull['state']}."]
        if pull["draft"]:
            return DRAFT, ["it is a draft; the queue takes it once it is ready."]
        if pull["base"] != repo.BASE:
            return HANDED, [f"it targets `{pull['base']}`, not `{repo.BASE}`."]
        refused = self.closing(pull) or self.review(pull)
        if refused:
            return HANDED, refused
        clash = self.clone.conflicts(self.clone.main, pull["head"])
        if clash is not None or pull.get("mergeable") is False:
            where = ", ".join(f"`{p}`" for p in clash or []) or "files only GitHub sees"
            return CONFLICT, [f"it conflicts with `{repo.BASE}` in {where}."]
        runs = self.hub.check_runs(pull["head"])
        result = checks.head(self.gate.required, runs, waited)
        if result.state in (checks.RED, checks.GREEN):
            stale = self.regression_verdict(pull, runs, result.state == checks.RED)
            if stale:
                return stale
        if result.state in (checks.RED, checks.NO_RUN):
            return HANDED, result.lines
        if result.state == checks.PENDING:
            return PENDING, result.lines
        owed_run = self.live_check(pull)
        if owed_run:
            return HANDED, owed_run
        held = self.gate.holds(pull["head"], runs)
        return (HELD, held) if held else (GREEN, result.lines)
