"""One task from start to settled: its worker works on it (and waits while a sub-team it
split off works), hands in, and a reviewer checks the report. Each review's result goes
to whoever can act on it: `fail` back to the worker, which can fix it; `pass`, `partial`
and a checkpoint's answer to the task's owner, who is also told when the task fails. The
first review is a full one; after that the same reviewer checks that its own findings
were fixed.

Every state change is written to the database before the next step, so `resume`
continues a task from where it was.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3

from . import assignments, progress
from .agent import run_agent
from .db import DB, OPEN
from .outcome import STOP_REASONS, Outcome
from .run import Run

log = logging.getLogger("swarm")

TEAM_STALLS = 2


class TaskJob:
    """The part of the Orchestrator that runs one task. It uses the Orchestrator's run,
    database and `waiting` (the tasks whose worker is idle while its sub-team works)."""

    run: Run
    db: DB
    waiting: set[str]

    async def _task_job(self, tid: str) -> None:
        run, db, cfg = self.run, self.db, self.run.cfg
        text = ""
        if db.find_agent(tid) is None:
            db.add_agent(tid, "worker", tid)
            text = assignments.worker_first(run, db.task(tid))
        while True:
            task = db.task(tid)
            if task["status"] == "running":
                out = await run_agent(run, tid, text)
                stalls = 0
                while out.kind == "idle":  # it split its task and waits for the pieces
                    stalls, out = await self._wait_for_team(tid, stalls)
                if out.kind != "report":
                    return self._stopped(tid, out)
                db.update_task(
                    tid,
                    status="reviewing",
                    attempts=task["attempts"] + 1,
                    summary=out.data["summary"],
                    how=out.data["how"],
                )
                db.event(tid, "report", {"attempt": task["attempts"] + 1})
                log.info("task %s handed in (report %d)", tid, task["attempts"] + 1)
                task = db.task(tid)

            reviewer, out = await self._review(tid, task)
            if out.kind != "verdict":
                return self._stopped(tid, out, reviewing=True)
            result, findings = out.data["result"], out.data["findings"]
            db.event(reviewer, "verdict", {"result": result})
            if result == "pass" and task["checkpoint"]:
                # The work is right. Whether the plan can go on from it is the owner's call, whatever the answer.
                db.update_task(
                    tid, status="held", findings=findings, gaps=None, holds=out.data["holds"]
                )
                log.info(
                    "checkpoint %s passed review, answer %s: its owner rules",
                    tid,
                    out.data["holds"],
                )
                self._tell_owner(tid, assignments.checkpoint_result(run, db.task(tid)))
                return
            if result == "pass":
                db.update_task(tid, status="done", findings=findings, gaps=None)
                log.info("task %s passed review", tid)
                self._tell_owner(
                    tid,
                    f"Task `{tid}` ({task['title']}) passed review.\n\nIts report:\n"
                    f"{task['summary']}\n\nIts files are in /task/work/{tid}/.",
                )
                return
            if result == "partial":
                # Right as far as it goes, and its worker can't get the rest: that is the owner's call.
                db.update_task(
                    tid,
                    status="partial",
                    findings=findings,
                    gaps=out.data["missing"],
                    holds=out.data["holds"],
                )
                log.info(
                    "task %s is partial after review %d: its owner decides", tid, task["attempts"]
                )
                self._tell_owner(
                    tid,
                    (
                        assignments.checkpoint_result(run, db.task(tid))
                        + "\n\nIt is also incomplete. "
                        if task["checkpoint"]
                        else ""
                    )
                    + f"Task `{tid}` ({task['title']}) was reviewed. What it delivered is right, but something that "
                    "was asked for is missing, and the reviewer judges that its worker would not get it by trying "
                    f"again.\n\nMissing:\n{out.data['missing']}\n\nIts report:\n{task['summary']}\n\nIts files are "
                    f"in /task/work/{tid}/.\n\nThis is yours to decide, with `decide`: accept the task as "
                    "delivered (it counts as done and what is missing stays recorded on it), or send it back with "
                    "what to do instead (a smaller target, another source, a different method). You can also "
                    "cancel it with `plan` and define a replacement. Tasks blocked by it wait for you.",
                )
                return
            fails = task["fails"] + 1
            log.info("task %s did not pass review %d", tid, task["attempts"])
            db.update_task(tid, fails=fails)
            if fails >= cfg.max_attempts:
                return self._fail_task(
                    tid,
                    f"its work was sent back {fails} times and still did not pass. "
                    f"The last reviewer's findings:\n{findings}",
                )
            db.update_task(tid, status="running", findings=findings)
            # In its inbox, so that a run killed while the worker is busy (compacting as it went
            # idle, say) still delivers it.
            text = ""
            run.send(
                tid,
                "system",
                f"The reviewer did not pass your work (failed review {fails} of at most {cfg.max_attempts})."
                f" Its findings:\n\n{findings}\n\nFix them and call `report` again; the same reviewer then "
                "checks that each finding is fixed. If a finding is wrong, say why in the report. If a finding "
                "asks for something you tried and could not get, don't try the same way again: put it in "
                "`not_done` with what you tried, and the task's owner decides.",
            )

    async def _review(self, tid: str, task: sqlite3.Row) -> tuple[str, Outcome]:
        """Review of the task's latest report. The first is a full review. After that the same reviewer
        checks that its own findings were fixed: a new reviewer starting over finds a different list of
        small problems each time, and work whose substance is right runs out of attempts."""
        fresh = f"{tid}.review{task['attempts']}"
        reviewer = task["reviewer"] or fresh
        out = await self._review_round(reviewer, task)
        if out.kind == "failed" and out.reason != "hard_stop" and reviewer != fresh:
            # It can't go on (its budget, its memory): a new reviewer starts from its findings.
            log.info("reviewer %s can't continue (%s); %s takes over", reviewer, out.reason, fresh)
            reviewer = fresh
            out = await self._review_round(reviewer, task, previous=task["findings"])
        return reviewer, out

    async def _review_round(
        self, reviewer: str, task: sqlite3.Row, previous: str | None = None
    ) -> Outcome:
        run, db, tid = self.run, self.db, task["id"]
        text = ""
        if db.find_agent(reviewer) is None:
            db.add_agent(reviewer, "reviewer", tid)
            text = assignments.reviewer_first(run, reviewer, task, previous)
            db.update_task(tid, reviewer=reviewer, asked=task["attempts"])
        elif task["asked"] < task["attempts"]:
            # In its inbox, so that a run killed right here still delivers it.
            run.send(reviewer, "system", assignments.review_again(run, task))
            db.update_task(tid, asked=task["attempts"])
        return await run_agent(run, reviewer, text)

    async def _wait_for_team(self, tid: str, stalls: int) -> tuple[int, Outcome]:
        """The worker of `tid` ended its turn with sub-tasks open: wake it when it has news."""
        run = self.run
        event = run.mail.setdefault(tid, asyncio.Event())
        while True:
            event.clear()
            if tid in self.db.waiting_mail():
                break
            if not progress.moving(run, tid):
                # Nothing under it is being worked on or can start: it has to act.
                if stalls >= TEAM_STALLS:
                    return stalls, Outcome("failed", reason="team_stalled")
                stalls += 1
                run.send(
                    tid,
                    "system",
                    "None of your sub-tasks is running or can start.\n"
                    + progress.overview(run, tid)
                    + "\nDo what is left yourself, replace or cancel them with `plan`, or call `report`.",
                )
                break
            self.waiting.add(tid)
            run.wake.set()  # its slot is free for its sub-tasks
            await event.wait()
        self.waiting.discard(tid)
        return stalls, await run_agent(run, tid)

    def _stopped(self, tid: str, out: Outcome, reviewing: bool = False) -> None:
        """A worker or reviewer ended without handing in."""
        if out.reason == "hard_stop":
            return  # the task keeps its state; `resume` continues it
        why = STOP_REASONS.get(out.reason, out.reason or out.kind)
        self._fail_task(tid, ("its review could not be completed: " if reviewing else "") + why)

    def _fail_task(self, tid: str, why: str) -> None:
        self.db.update_task(tid, status="failed", findings=why)
        self.db.event(tid, "task_failed", why[:500])
        log.info("task %s failed: %s", tid, why.splitlines()[0])
        for t in self.db.descendants(tid):  # its sub-team stops with it
            if t["status"] in OPEN:
                self.db.update_task(t["id"], status="cancelled")
        task = self.db.task(tid)
        self._tell_owner(
            tid,
            f"Task `{tid}` ({task['title']}) failed: {why}\n\nWhat it left is in "
            f"/task/work/{tid}/. Decide what to do: define a replacement under a new id (and "
            "point the tasks blocked by it at the replacement), or go on without it and say so "
            "in what you hand in.",
        )

    def _tell_owner(self, tid: str, text: str) -> None:
        """Tell whoever planned this task (the lead, or the worker that split its own) how it ended."""
        run = self.run
        owner = self.db.task(tid)["parent"]
        text += progress.what_next(run, owner, settled=tid)
        run.send(owner or "lead", "system", text)
