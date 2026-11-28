"""The tools that hand an assignment in: a worker's `report`, a reviewer's `verdict` and
the lead's `finish`. Each one that is accepted returns the Outcome that ends the
assignment; one that is refused says what to fix.

A verdict is `pass`, `fail` or `partial` (right as far as it goes, something asked for
is missing, and another try would not get it). On a checkpoint the reviewer also
answers its question (`holds`).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from . import progress, safeio
from .db import OPEN
from .outcome import Outcome, Result
from .run import Run
from .safeio import _own_file

DELIVERABLE_MAX = 50 * 1024 * 1024
RESULTS = ("pass", "partial", "fail")
HOLDS = ("yes", "no", "unclear")
NOT_DONE = "Not delivered, and why:"  # heads that part of a report, wherever the report is shown


async def _report(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    if closed:
        return (
            "Your task is already handed in; you were woken to answer a message. Answer with `send_message`.",
            True,
            None,
        )
    summary = inp.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return "`summary` is empty: the report is what the rest of the team sees.", True, None
    limit = run.cfg.summary_chars
    if len(summary) > limit:
        return (
            (
                f"The summary is {len(summary):,} characters; the limit is {limit:,}. Keep the result and what the "
                "lead needs; put the detail in a file in your folder and name it."
            ),
            True,
            None,
        )
    not_done = inp.get("not_done").strip() if isinstance(inp.get("not_done"), str) else ""
    if len(not_done) > limit // 2:
        return (
            (
                f"`not_done` is {len(not_done):,} characters; the limit is {limit // 2:,}. Name each thing and the "
                "reason; put the detail in a file in your folder."
            ),
            True,
            None,
        )
    still = [t["id"] for t in run.db.children(agent) if t["status"] in OPEN]
    if still:
        text = (
            f"Your sub-tasks are still open: {', '.join(still)}. End your turn to wait for them, or cancel them "
            "with `plan`. Your report covers the whole task, so it comes after them."
        )
        if waiting := progress.undecided(run, agent):
            text += f" Waiting for your decision (`decide`): {', '.join(waiting)}."
        return text, True, None
    how = inp.get("how") if isinstance(inp.get("how"), str) else ""
    report = summary.strip() + (f"\n\n{NOT_DONE}\n{not_done}" if not_done else "")
    return (
        "Handed in. A reviewer will check it. If something in it is wrong you get the findings to fix; if "
        "something is missing that you could not get, whoever gave you the task decides what happens.",
        False,
        Outcome("report", {"summary": report, "how": how.strip()[:limit]}),
    )


async def _verdict(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    if closed:
        return "Your review is already handed in; answer with `send_message`.", True, None
    result, findings = inp.get("result"), inp.get("findings")
    if result not in RESULTS:
        return "`result` must be `pass`, `partial` or `fail`.", True, None
    if not isinstance(findings, str) or len(findings.strip()) < 20:
        return (
            "`findings` is missing: say what you checked and how, and each problem if it didn't pass.",
            True,
            None,
        )
    missing = inp.get("missing").strip() if isinstance(inp.get("missing"), str) else ""
    if result == "partial" and len(missing) < 20:
        return (
            (
                "`missing` is empty: with `partial`, list each thing asked for that is not delivered and what you "
                "did to check that it can't be."
            ),
            True,
            None,
        )
    if result != "partial" and missing:
        return (
            (
                "`missing` goes with `partial` only. If what is missing could still be delivered by trying again, "
                "the result is `fail` and it belongs in `findings`. If it can't be, and the rest is right, the "
                "result is `partial`."
            ),
            True,
            None,
        )
    task = run.db.task(row["task"]) if row["task"] else None
    holds = None
    if task is not None and task["checkpoint"] and result != "fail":
        holds = inp.get("holds")
        if holds not in HOLDS:
            return (
                (
                    "This task is a checkpoint, so `holds` is needed: `yes`, `no` or `unclear`, your answer to its "
                    f"question from the result. The question: {task['checkpoint']}"
                ),
                True,
                None,
            )
    return (
        "Verdict recorded.",
        False,
        Outcome(
            "verdict",
            {
                "result": result,
                "findings": findings.strip()[:8000],
                "missing": missing[:4000],
                "holds": holds,
            },
        ),
    )


async def _finish(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    db = run.db
    if not db.get_meta("goal"):
        return (
            "Set the plan first (`plan` with `goal` and `done_when`), even if it has no tasks.",
            True,
            None,
        )
    summary = inp.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return "`summary` is empty.", True, None
    busy = [t["id"] for t in db.tasks() if t["status"] in ("running", "reviewing")]
    pending = [t["id"] for t in db.tasks() if t["status"] == "pending"]
    if busy:
        return (
            (
                f"Tasks are still being worked on: {', '.join(busy)}. End your turn; you are woken when they settle. "
                "Or cancel them with `plan`."
            ),
            True,
            None,
        )
    if waiting := progress.undecided(run):
        return (
            (
                f"Tasks wait for your decision: {', '.join(waiting)}. Settle each with `decide`: accept it, or "
                "send it back with what to do instead."
            ),
            True,
            None,
        )
    if pending and not run.budget.winding_down:
        return (
            (
                f"Tasks have not started: {', '.join(pending)}. Cancel them with `plan` if they are not needed, or "
                "fix what blocks them."
            ),
            True,
            None,
        )
    try:
        root, rel = _own_file(run, agent, inp.get("path"))
        data = safeio.read_beneath(root, rel, DELIVERABLE_MAX)
    except safeio.UnsafePath as e:
        return f"Can't read the deliverable: {e}", True, None
    if not data.strip():
        return "The deliverable file is empty.", True, None
    for tid in pending:  # the budget is used up: what never started is dropped
        db.update_task(tid, status="cancelled")
    name = Path(rel).name
    out = (
        run.cfg.run_dir / "deliverable"
    )  # mounted in running sandboxes: empty it, don't replace it
    for old in out.iterdir():
        old.unlink()
    (out / name).write_bytes(data)
    return (
        "Handed in. A final reviewer checks it against `done_when`; end your turn.",
        False,
        Outcome("finish", {"file": name, "summary": summary.strip()[:4000]}),
    )
