"""The end of a run: the final review of the deliverable, by the same rule as a task's
review (task_job.py). The first is a full review against `done_when`; when the lead hands
in again, the same reviewer checks that its own findings were fixed, and a new one takes
over, with those findings, only when it can't continue. The verdict sets the run's status:
`done`, `done_with_gaps`, `done_unverified`, or back to the lead to fix.
"""

from __future__ import annotations

import logging

from . import assignments
from .agent import compact_on_leaving, run_agent
from .db import DB
from .outcome import STOP_REASONS, Outcome
from .run import Run

log = logging.getLogger("swarm")


class FinalReview:
    """The part of the Orchestrator that reviews the deliverable. It uses the Orchestrator's
    run and database."""

    run: Run
    db: DB

    async def _final_job(self) -> None:
        """Review `n` of the deliverable, by the same rule as a task's review (`_review`): the first is a
        full review, and after that the same reviewer checks that its own findings were fixed."""
        run, db, cfg = self.run, self.db, self.run.cfg
        n = db.get_meta("final_reviews", 1)
        fresh = f"final.review{n}"
        reviewer = db.get_meta("final_reviewer")
        if reviewer is None:
            reviewer = fresh
            db.set_meta("final_reviewer", reviewer)
        out = await self._final_round(reviewer, n)
        if out.kind == "failed" and out.reason != "hard_stop" and reviewer != fresh:
            # It can't go on (its budget, its memory): a new reviewer starts from its findings.
            log.info(
                "final reviewer %s can't continue (%s); %s takes over", reviewer, out.reason, fresh
            )
            reviewer = fresh
            db.set_meta("final_reviewer", reviewer)
            out = await self._final_round(reviewer, n)
        if out.kind == "failed" and out.reason == "hard_stop":
            return
        result = out.data["result"] if out.kind == "verdict" else "fail"
        findings = (
            out.data["findings"]
            if out.kind == "verdict"
            else f"The final review could not be completed: {STOP_REASONS.get(out.reason, out.reason)}."
        )
        if result == "partial":
            findings += f"\n\nAsked for and not delivered:\n{out.data['missing']}"
        db.set_meta("final_findings", findings)
        db.set_meta("final_pending", False)
        db.event(reviewer, "final_verdict", {"result": result})
        if result == "pass":
            db.set_meta("status", "done")
        elif result == "partial":
            # What the deliverable says holds, and it can't be made complete: the user decides what that is worth.
            db.set_meta("status", "done_with_gaps")
        elif n >= cfg.max_final_reviews or run.budget.winding_down:
            db.set_meta("status", "done_unverified")
        else:
            run.send(
                "lead",
                "system",
                f"The final reviewer did not pass the deliverable (review {n} of at most "
                f"{cfg.max_final_reviews}). Its findings:\n\n{findings}\n\nFix the deliverable, with new tasks "
                "if it needs them, and call `finish` again. The same reviewer then checks that each of these "
                "findings is fixed.",
            )
            await compact_on_leaving(run, reviewer)  # it checks the deliverable that comes back
        log.info("final review %d: %s", n, result)
        run.wake.set()

    async def _final_round(self, reviewer: str, n: int) -> Outcome:
        run, db = self.run, self.db
        deliverable = db.get_meta("deliverable")
        text = ""
        if db.find_agent(reviewer) is None:
            db.add_agent(reviewer, "reviewer")
            text = assignments.final_first(
                run,
                reviewer,
                deliverable["file"],
                deliverable["summary"],
                previous=db.get_meta("final_findings") if n > 1 else None,
            )
            db.set_meta("final_asked", n)
        elif db.get_meta("final_asked", 1) < n:
            # In its inbox, so that a run killed right here still delivers it.
            run.send(
                reviewer,
                "system",
                assignments.final_again(run, n, deliverable["file"], deliverable["summary"]),
            )
            db.set_meta("final_asked", n)
        return await run_agent(run, reviewer, text)
