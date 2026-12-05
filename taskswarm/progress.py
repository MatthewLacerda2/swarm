"""Where the plan stands: which tasks can start, which never can because something they
depend on failed, which wait for their owner's decision, and what an owner is shown of its
tasks when it asks or when one of them settles.

Nothing here changes the plan; `plan.apply` does that.
"""

from __future__ import annotations

import json

from . import config
from .db import OPEN
from .run import Run


def ready(run: Run) -> list[str]:
    """Pending tasks whose blockers have all passed review, oldest first.

    A sub-task also needs its parent to be at work: nothing starts under a task that
    is being reviewed, has failed or was cancelled.
    """
    status = {t["id"]: t["status"] for t in run.db.tasks()}
    return [
        t["id"]
        for t in run.db.tasks()
        if t["status"] == "pending"
        and all(status.get(b) == "done" for b in json.loads(t["blocked_by"]))
        and (t["parent"] is None or status.get(t["parent"]) == "running")
    ]


def stuck(run: Run, owner: str | None = None) -> list[str]:
    """An owner's pending tasks that can never start: something they depend on failed."""
    status = {t["id"]: t["status"] for t in run.db.tasks()}
    return [
        t["id"]
        for t in run.db.children(owner)
        if t["status"] == "pending"
        and any(status.get(b) == "failed" for b in json.loads(t["blocked_by"]))
    ]


def undecided(run: Run, owner: str | None = None) -> list[str]:
    """An owner's tasks that wait for its decision: reviewed as partial, or a checkpoint that passed."""
    return [t["id"] for t in run.db.children(owner) if t["status"] in ("partial", "held")]


def moving(run: Run, owner: str | None = None) -> list[str]:
    """An owner's open tasks that are being worked on or can still start without it doing anything."""
    bad = stuck(run, owner) + undecided(run, owner)
    return [t["id"] for t in run.db.children(owner) if t["status"] in OPEN and t["id"] not in bad]


def overview(run: Run, owner: str | None = None) -> str:
    """An owner's tasks. The lead sees its own tasks, not the pieces workers split them into."""
    rows = run.db.children(owner)
    if not rows:
        return "You have no sub-tasks." if owner else "The plan has no tasks."
    lines = []
    for t in rows:
        line = f"- `{t['id']}` {t['status']}: {t['title']}"
        if t["model"] and t["model"] != run.cfg.worker_model:
            line += f" [{config.short(t['model'])}]"
        if t["checkpoint"]:
            line += (
                " [checkpoint"
                + (
                    f", answer {t['holds']}"
                    if t["holds"] and t["status"] in ("held", "done")
                    else ""
                )
                + "]"
            )
        blockers = json.loads(t["blocked_by"])
        if blockers and t["status"] == "pending":
            line += f" (blocked by {', '.join(blockers)})"
        lines.append(line)
    if bad := stuck(run, owner):
        lines.append(f"Can never start, because a task they depend on failed: {', '.join(bad)}.")
    if waiting := undecided(run, owner):
        lines.append(
            f"Waiting for your decision (`decide`): {', '.join(waiting)}. What each found or is missing "
            "was sent to you when it was reviewed."
        )
    return "\n".join(lines)


def what_next(run: Run, owner: str | None = None, settled: str | None = None) -> str:
    """Added to what an owner is told when one of its tasks settles: what can't start, what waits for
    its decision, and what is left to do. `settled` is the task the text is already about."""
    text = ""
    if bad := stuck(run, owner):
        text += f"\n\nCan never start because of a failed task: {', '.join(bad)}."
    waiting = undecided(run, owner)
    if others := [t for t in waiting if t != settled]:
        text += f"\n\nWaiting for your decision (`decide`): {', '.join(others)}."
    if still := moving(run, owner):
        text += f"\n\nStill open: {', '.join(still)}." + (
            "" if waiting else " End your turn unless the plan should change."
        )
    elif waiting:
        pass  # the next step is the decision, and the text already says so
    elif owner:
        text += (
            "\n\nNone of your sub-tasks is running or waiting to start.\n"
            + overview(run, owner)
            + "\nPut the results together, do what is left yourself, and call `report`."
        )
    else:
        text += (
            "\n\nNo task is running or waiting to start.\n"
            + overview(run)
            + "\nIf the goal is met and each conclusion you will draw has been tested by a search for evidence "
            "against it, or can't be and the deliverable will say why, write the deliverable, each conclusion with "
            "its word on the scale of how sure, and call `finish`; otherwise add tasks."
        )
    return text
