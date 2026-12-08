"""Runs the plan: starts each task when its blockers have passed review, puts every
report in front of a reviewer, sends wrong work back to its worker and incomplete work
to its owner, and wakes whoever owns a task (the lead, or the worker that split its
task) when something it has to know happens.

Nothing here decides what the work is; that is the plan. This is the part of a
company that doesn't need judgment: the schedule, the hand-offs and the rule that
nothing counts as done until someone else has checked it.

What happens to one task, from its start to its owner being told how it ended, is in
task_job.py (TaskJob); the final review of the deliverable is in final_review.py
(FinalReview). Both are parts of the Orchestrator class. This file holds the loop and
what starts when: the planner, the lead, the tasks, the final review and the mail.

Every state change is written to the database before the next step, so a run that
is killed (a crash, a power cut) continues from where it was: `resume`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

from . import assignments, config, leaving, planner, progress, prompts, readme
from .agent import run_agent
from .final_review import FinalReview
from .outcome import STOP_REASONS, Outcome
from .run import Run
from .searches import SearchGate
from .task_job import TaskJob

log = logging.getLogger("swarm")

FINISHED = ("done", "done_with_gaps", "done_unverified")
# Why the planner stopped without a plan, in words for the user (outcome.STOP_REASONS speaks of tasks).
PLANNER_STOPS = {
    "calls": "it used all its calls (plan_max_calls)",
    "agent_budget": "it has not enough money left for another call (planner_budget)",
    "compact_budget": "it has not enough money left to compact its memory at full length (planner_budget)",
    "context": "its memory overflowed",
    "api_error": "the model API kept failing",
    "silent": "it stopped without calling `plan`",
    "refusal": "the model refused to continue",
    "sandbox": "its terminal could not be started",
}
MAX_STALLS = 3


class Orchestrator(TaskJob, FinalReview):
    def __init__(self, run: Run) -> None:
        self.run = run
        self.db = run.db
        self.jobs: dict[str, asyncio.Task] = {}
        self.waiting: set[str] = set()  # tasks whose worker is idle while its sub-team works
        self.stalls = 0
        self.gate = SearchGate(run)

    # --- the loop ----------------------------------------------------------------------

    async def run_until_done(self) -> str:
        db, run = self.db, self.run
        if db.get_meta("status") in FINISHED:
            return db.get_meta("status")
        db.set_meta("status", "running")
        db.set_meta("status_reason", "")  # why it stopped last time, if it did, is no longer so
        await self.gate.start()
        run.search_port = self.gate.port
        if db.find_agent("lead") is not None:
            run.send(
                "lead",
                "system",
                "The run was interrupted and has resumed.\n" + progress.overview(run),
            )
        elif self._use_planner():
            self._start("planner", self._planner_job())
        elif db.get_meta("status") == "running":  # not stopped by `_use_planner`
            self._start_lead(
                planned=bool(db.get_meta("goal"))
            )  # a plan the user gave is already set
        try:
            while True:
                run.wake.clear()
                self._reap()
                status = db.get_meta("status")
                if status in FINISHED or status == "failed":
                    break
                if run.budget.hard_stopped:
                    for name in self.waiting & set(self.jobs):  # idle workers; `resume` wakes them
                        self.jobs[name].cancel()
                    if not self.jobs and not run.leaving:  # nothing in flight holds money
                        db.set_meta("status", "paused")
                        break
                else:
                    self._notices()
                    self._start_tasks()
                    self._start_final_review()
                    self._deliver_mail()
                    if not self.jobs and not run.leaving and not self._nudge_lead():
                        db.set_meta("status", "stalled")
                        break
                waiter = asyncio.create_task(run.wake.wait())
                await asyncio.wait(
                    [waiter, *self.jobs.values(), *run.leaving], return_when=asyncio.FIRST_COMPLETED
                )
                waiter.cancel()
        finally:
            for job in self.jobs.values():
                job.cancel()
            await asyncio.gather(*self.jobs.values(), return_exceptions=True)
            await leaving.pending(run)  # their money is settled before the run says what it spent
            await self.gate.close()
        status = db.get_meta("status")
        db.event(None, "stopped", {"status": status, "spent": run.budget.spent})
        log.info("stopped: %s (US$ %.3f spent)", status, run.budget.spent)
        return status

    def _start(self, name: str, coro: Coroutine[Any, Any, Outcome | None]) -> None:
        self.jobs[name] = asyncio.create_task(coro, name=name)

    def _reap(self) -> None:
        for name, job in list(self.jobs.items()):
            task = self.db.find_task(name)
            if task is not None and task["status"] == "cancelled" and not job.done():
                job.cancel()  # cancelled while it was being worked on
                continue
            if not job.done():
                continue
            del self.jobs[name]
            self.waiting.discard(name)
            if job.cancelled():
                continue
            if exc := job.exception():
                log.error("job %s crashed", name, exc_info=exc)
                self.db.event(name, "crash", repr(exc)[:2000])
                if task is not None and task["status"] in ("running", "reviewing"):
                    self._fail_task(name, "an internal error stopped it")
                elif name == "lead":
                    self.db.set_meta("status", "failed")
                    self.db.set_meta("status_reason", f"the lead's turn crashed: {exc!r}"[:500])
                elif name == "planner":
                    self._stop_without_plan(
                        f"the planner ended without a plan: its turn crashed: {exc!r}"[:300]
                    )

    # --- the plan's first draft --------------------------------------------------------------

    def _use_planner(self) -> bool:
        """The planner runs when one is set and one of its calls, at worst, fits the budget.

        A planner that fits no more on a resumed run (its settings or the budget were changed)
        stops the run instead: one that already started never leaves the lead to plan alone."""
        cfg = self.run.cfg
        if (
            self.db.get_meta("planner_done")
            or self.db.get_meta("planned_by")  # its plan was accepted before the run was killed
            or not cfg.plan_model
            or cfg.plan_model == cfg.lead_model
        ):
            return False  # no planner, or the lead is the same model and plans itself
        worst = config.worst_call(cfg.plan_model, cfg.plan_max_tokens)
        if not cfg.planner_fits() and self.db.find_agent("planner") is not None:
            self.db.event(None, "planner_refused", {"worst_call": worst})
            self._stop_without_plan(
                "the run has no plan yet and its planner was not called again: one of its calls can cost "
                f"up to US$ {worst:.2f} ({cfg.plan_max_tokens:,}-token replies on {cfg.plan_model}), more "
                f"than planner_budget (US$ {cfg.planner_budget:.2f}) or a third of the run's budget "
                f"(US$ {cfg.run_budget / 3:.2f}) allows",
                "one of its calls fits: lower plan_max_tokens, or raise planner_budget or --budget",
            )
            return False
        left = self.run.budget.agent_left("planner")
        if self.db.find_agent("planner") is not None and left < worst:
            self.db.event(None, "planner_refused", {"worst_call": worst, "left": left})
            self._stop_without_plan(
                "the run has no plan yet and its planner was not called again: what is left of "
                f"planner_budget (US$ {max(left, 0):.2f} of {cfg.planner_budget:.2f}) is less than one of "
                f"its calls can cost at full length (US$ {worst:.2f}), so it could make only shortened "
                "replies, or none",
                "one of its calls fits at full length: raise planner_budget",
            )
            return False
        if not cfg.planner_fits():
            log.info(
                "no planner: one %s call can cost up to US$ %.2f, too much for this budget; the lead plans",
                cfg.plan_model,
                worst,
            )
            self.db.event(None, "planner_skipped", {"worst_call": worst})
            self.db.set_meta("planner_done", True)
            return False
        return True

    async def _planner_job(self) -> None:
        """A stronger model drafts the plan; the lead owns it from then on.

        A run given a planner never goes on without the planner's plan: if the planner ends
        without one the gates accepted, the run stops and says why, and no lead starts. The
        planner is not marked done, so `resume` gives it another turn: its calls are counted
        anew, its money is not."""
        run, db = self.run, self.db
        if db.find_agent("planner") is None:
            db.add_agent("planner", "planner")
            text = planner.planner_first(run)
        else:  # a resumed run: told its limits again, as a resume may have changed them
            text = planner.planner_resumed(run)
        out = await run_agent(run, "planner", text)
        if out.kind == "failed" and out.reason == "hard_stop":
            return
        planned = out.kind == "planned"
        db.event("planner", "planner_done", {"planned": planned, "reason": out.reason})
        if planned:
            self._start_lead(planned=True)
        else:
            self._stop_without_plan(
                f"the planner ended without a plan the gates accepted: "
                f"{PLANNER_STOPS.get(out.reason, out.reason or out.kind)}"
            )

    def _stop_without_plan(self, why: str, change: str = "") -> None:
        """Stop a run whose planner gave no plan, saying `why` (a sentence, from its start) and what
        `resume` needs (`change`)."""
        cfg = self.run.cfg
        then = (
            f"another turn once {change}"
            if change
            else f"another {cfg.plan_max_calls} calls, with what is left of its money: raise "
            "planner_budget with --set if that ran out"
        )
        reason = f"{why}. No lead was started. `swarm resume {cfg.run_id}` gives the planner {then}"
        log.info("the run stops: %s", reason)
        self.db.set_meta("status", "failed")
        self.db.set_meta("status_reason", reason)
        self.run.wake.set()

    def _start_lead(self, planned: bool) -> None:
        self.db.set_meta("planner_done", True)
        self.db.add_agent("lead", "lead")
        self._start("lead", self._lead_job(assignments.lead_first(self.run, planned)))
        self.run.wake.set()

    # --- what can start ----------------------------------------------------------------

    def _notices(self) -> None:
        run = self.run
        if self.db.find_agent("lead") is None:
            return
        # The lead and the workers at work are told; reviewers are not, a review is not cut short.
        if (searched := self.gate.crossed()) is not None:
            for name in ["lead", *self._workers_at_work()]:
                run.send(
                    name,
                    "system",
                    prompts.search_notice(run.cfg, searched, self.gate.used),
                    quiet=True,
                )
        mark = run.budget.crossed()
        if mark is None:
            return
        run.send("lead", "system", prompts.budget_notice_lead(run, mark), quiet=mark < 100)
        for name in self._workers_at_work():
            run.send(name, "system", prompts.budget_notice_worker(run, mark), quiet=True)
        if mark >= 100:
            self.db.event(None, "wind_down", {"spent": run.budget.spent})
            self._wind_down_teams()

    def _workers_at_work(self) -> list[str]:
        out = []
        for name in sorted(self.run.active):
            row, task = self.db.agent(name), self.db.find_task(name)
            if row["role"] == "worker" and task is not None and task["status"] == "running":
                out.append(name)
        return out

    def _wind_down_teams(self) -> None:
        """The budget is used up: sub-tasks that never started are dropped and their owners told."""
        dropped: dict[str, list[str]] = {}
        for t in self.db.tasks():
            if t["parent"] and t["status"] == "pending":
                self.db.update_task(t["id"], status="cancelled")
                dropped.setdefault(t["parent"], []).append(t["id"])
        for owner, ids in dropped.items():
            self.run.send(
                owner,
                "system",
                f"The run's budget is used up, so no new task starts. Your sub-tasks that had not started "
                f"were dropped: {', '.join(ids)}. Put together what exists and call `report`, saying what "
                "is missing.",
            )

    def _start_tasks(self) -> None:
        run = self.run
        # A worker waiting for its sub-team holds no slot: its sub-tasks need them.
        working = [
            n for n in self.jobs if self.db.find_task(n) is not None and n not in self.waiting
        ]
        # Tasks a previous process left in the middle go first.
        for t in self.db.tasks():
            if t["status"] in ("running", "reviewing") and t["id"] not in self.jobs:
                self._start(t["id"], self._task_job(t["id"]))
                working.append(t["id"])
        if run.budget.winding_down:
            return
        for tid in progress.ready(run):
            if len(working) >= run.cfg.max_parallel:
                break
            self.db.update_task(tid, status="running")
            self.db.event(tid, "task_started")
            log.info("task %s started: %s", tid, self.db.task(tid)["title"])
            self._start(tid, self._task_job(tid))
            working.append(tid)
            self.stalls = 0

    def _start_final_review(self) -> None:
        if self.db.get_meta("final_pending") and "final" not in self.jobs:
            self._start("final", self._final_job())

    def _deliver_mail(self) -> None:
        """Wake agents that have mail and aren't working: the lead, or one that already handed in."""
        for agent in self.db.waiting_mail():
            if agent in self.run.active or agent in self.jobs or f"answer:{agent}" in self.jobs:
                continue
            row = self.db.find_agent(agent)
            if row is None:
                continue
            if agent == "lead":
                if "final" not in self.jobs:  # the lead waits for the final review's result
                    self._start("lead", self._lead_job())
            elif (row["task"] or "final") not in self.jobs:  # that job, while it runs, delivers it
                self._start(f"answer:{agent}", run_agent(self.run, agent, closed=True))

    def _nudge_lead(self) -> bool:
        """Nothing is running and the lead is idle: tell it where things stand. False = give up."""
        if self.db.get_meta("final_pending") or self.db.find_agent("lead") is None:
            return True
        self.stalls += 1
        if self.stalls > MAX_STALLS:
            self.db.set_meta(
                "status_reason", "the lead stopped acting while the work was unfinished"
            )
            return False
        self.run.send(
            "lead",
            "system",
            "Nothing is running and you have not finished.\n"
            + progress.overview(self.run)
            + f"\nAdd or fix tasks with `plan`, or write the deliverable, {prompts.CONCLUSIONS}, and call `finish`.",
        )
        self._deliver_mail()
        return True

    # --- the lead ----------------------------------------------------------------------

    async def _lead_job(self, text: str = "") -> None:
        out = await run_agent(self.run, "lead", text)
        if out.kind == "finish":
            n = self.db.get_meta("final_reviews", 0) + 1
            self.db.set_meta("final_reviews", n)
            self.db.set_meta("deliverable", out.data)
            self.db.set_meta("final_pending", True)
            self.db.event("lead", "finish", out.data)
            log.info("the lead handed in %s", out.data["file"])
            self.stalls = 0
        elif out.kind == "failed" and out.reason != "hard_stop":
            self.db.set_meta("status", "failed")
            self.db.set_meta(
                "status_reason",
                f"the lead can't continue: {STOP_REASONS.get(out.reason, out.reason)}",
            )
        self.run.wake.set()


async def execute(run: Run) -> str:
    """Run until the work is done or can't go on. The run folder's README is current when it returns."""
    readme.write(run)
    try:
        return await Orchestrator(run).run_until_done()
    finally:
        readme.write(run)


def summary(run: Run) -> dict:
    """What a caller needs after a run."""
    db = run.db
    deliverable = db.get_meta("deliverable")
    return {
        "status": db.get_meta("status"),
        "reason": db.get_meta("status_reason"),
        "spent": round(run.budget.spent, 4),
        "deliverable": str(run.cfg.run_dir / "deliverable" / deliverable["file"])
        if deliverable
        else None,
        "summary": deliverable["summary"] if deliverable else None,
        "final_findings": db.get_meta("final_findings"),
        "tasks": {t["id"]: t["status"] for t in db.tasks()},
        "store": dict(run.store.counts),
        "signals": run.store.signals,
    }
