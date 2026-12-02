"""Whether the `regression` verdict on a head answers for what the merge closes now. Pure.

`CLAUDE.md` (*Pull Requests*): a fix carries a test that fails without it.
CI's `regression` job (`tools/regression.py`) judges that once per run, from
what the pull request closes when it runs, and records what it read on its
check run: a notice titled `regression reading` (`regression_owed.reading`).
What a pull request closes can change with no push, and so with no run: an
edited description or title, `fix` put on an issue. So before a merge the
queue reads it again by the same rule (`closing.owing`) and compares
([`stands`]):

- **The same reading**, or nothing owed now and nothing recorded (a run of a
  `tools/regression.py` from before the notice): the verdict stands, once the
  job's own newest run passed.
- **Another reading** (or that it could not read one, or a run that failed
  before it printed one): the job is re-run, and `CI ok` with it, since it
  needs the job. The pull request waits for it like any pending check; a
  re-run for the same reading that still disagrees is handed back, and so is
  one that has not started after [`RERUN_STARTS_SECONDS`]. The re-run asked
  for is kept in the queue's memory, so a watch restarted after a reboot does
  not ask twice.
- **A run that passed with no reading where a test is owed now**: handed back
  with no re-run. It predates the notice, and a re-run tests the same merge
  commit, so it could not record one either; a push, or draft and ready
  again, makes a run that does. So is a head that owes a test and has no
  `regression` run at all: absent is not green.

A red head is an answer at once (`checks.py`): while `regression` is still
running, or when its own run passed, the red is left to speak.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from tools import regression_owed
from tools.merge_queue import checks

# The `ci.yml` job, whose check runs carry its name, posted by GitHub Actions'
# app (the ruleset names the same app for `CI ok`).
JOB = checks.Required("regression", 15368)
NOTHING = regression_owed.reading([], "")
WAIT, RERUN, HAND = "wait", "rerun", "hand back"
# How long a re-run GitHub accepted may take to show up as a new run.
RERUN_STARTS_SECONDS = 600


@dataclass(frozen=True)
class Asked:
    """A re-run the queue asked for: the reading it was for, the run re-run,
    and when."""

    reading: str
    run: int
    at: datetime | None = None

    @staticmethod
    def kept(entry: dict | None, head: str) -> Asked | None:
        """The re-run the queue's memory keeps for this head, if any."""
        if not entry or entry.get("head") != head:
            return None
        at = datetime.fromisoformat(entry["at"]) if entry.get("at") else None
        return Asked(entry["reading"], entry["run"], at)


def recorded(annotations: list[dict]) -> str | None:
    """The reading a `regression` check run recorded, or `None`: the first, as
    `plan` writes it before any test runs (and a test's output can say anything)."""
    said = [
        a.get("message") or "" for a in annotations if a.get("title") == regression_owed.READING
    ]
    return said[0].strip().strip('"') if said else None


def stands(
    now: str,
    runs: list[dict],
    said: str | None,
    asked: Asked | None,
    red: bool,
    at: datetime,
) -> tuple[str, list[str]] | None:
    """`None` when the head's `regression` verdict answers for `now`, the
    reading at merge time; else what to do ([`WAIT`], [`RERUN`], [`HAND`]) and why.

    `runs` are the head's `regression` check runs, oldest first; `said` what the
    newest recorded; `asked` the re-run the queue asked for on this head, if
    any; `red` whether the head's CI is red.
    """
    owes = now != NOTHING
    if not runs:
        return (HAND, [f"{now}, but no `regression` run on this head judged it."]) if owes else None
    run = runs[-1]
    if red and run.get("status") != "completed":
        return None  # red is an answer at once, whatever is still running
    # A re-run's `CI ok` is queued a few seconds after the job it needs finished.
    if run.get("status") != "completed" or (len(runs) > 1 and checks.stirring(run, at)):
        return WAIT, ["the `regression` job is running again; waiting for it and `CI ok`."]
    passed = run.get("conclusion") == "success"
    if said == now or (said is None and not owes):
        if passed or red:
            return None
        return HAND, [f"`regression` concluded {run.get('conclusion')}: {run.get('html_url')}"]
    if red and passed:
        return None
    if said is None and checks.stirring(run, at):
        return WAIT, ["`regression` has just finished; reading what it recorded next pass."]
    if said is None and passed:
        return HAND, [
            f"{now}, but `regression` on this head recorded no reading: its run predates"
            " the record, and a re-run would test the same merge commit.",
            "Push, or mark it draft and ready again, for a run that records one.",
        ]
    judged = f"`regression` judged that {said}" if said else "`regression` recorded no reading"
    if asked is None or asked.reading != now:
        why = "what it closes changed since CI ran" if said else "its run failed first"
        return RERUN, [f"{why}: {judged}; now {now}."]
    if asked.run == run.get("id"):
        if not asked.at or (at - asked.at).total_seconds() <= RERUN_STARTS_SECONDS:
            return WAIT, ["re-ran the `regression` job; waiting for its new run to start."]
        return HAND, [
            f"the `regression` re-run asked for at {asked.at:%H:%M} UTC has not started.",
            "Re-run the job from its page, or push, to get a run.",
        ]
    return HAND, [
        f"{judged} on a re-run asked for that reading, but the queue reads that {now}.",
        f"Look at the run: {run.get('html_url')}",
    ]
