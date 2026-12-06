"""What an agent is told about its assignment: the first message of the planner, the
lead, a worker, a task's reviewer and the final reviewer; what a reviewer is sent when
the work is handed in again; and the result of a checkpoint, sent to its owner to rule on.
What every agent shares (the system prompt) is in prompts.py.
"""

from __future__ import annotations

import json
import sqlite3

from . import config
from .derivations import listed_derived
from .observations import listed
from .personal import listed as listed_personal
from .prompts import (
    AGREEING,
    COPIES,
    COPIES_MISSING,
    DERIVED,
    PERSONAL,
    WORTH_MOST,
    _budget,
    identity,
)
from .run import Run


def planner_first(run: Run) -> str:
    """The planner's assignment, with the limits that are its own (the system prompt's are the team's)."""
    cfg = run.cfg
    team = (
        f" (the team's are {cfg.max_tokens:,}, as Limits says)"
        if cfg.plan_max_tokens != cfg.max_tokens
        else ""
    )
    limits = (
        "# Your limits\n\n"
        f"- You have {cfg.plan_max_calls} model calls and US$ {cfg.planner_budget:.2f} to set the plan. You are "
        "told when 80% of your calls are used, then at every 5%, then at every 1% from 95%.\n"
        f"- Each of your replies can be at most {cfg.plan_max_tokens:,} tokens, your thinking included{team}. "
        "A `plan` call is one reply, so the whole plan has to fit in it after your thinking. A reply cut off "
        "at the limit does nothing, and is paid for all the same.\n"
        "- The gates check the plan when you send it. If they refuse it, nothing is set: fix what they list "
        "and call `plan` again.\n"
        "- If your calls or your money run out before the gates accept a plan, the run stops there. Nobody "
        "plans in your place."
    )
    return (
        f"{identity('planner', 'planner')}\n\n# The task\n\n{run.db.get_meta('task')}\n\n{limits}"
    )


def lead_first(run: Run, planned: bool) -> str:
    parts = [identity("lead", "lead"), f"# The task\n\n{run.db.get_meta('task')}"]
    if planned:
        tasks = []
        for t in run.db.children(None):
            blockers = json.loads(t["blocked_by"])
            after = f" (after {', '.join(blockers)})" if blockers else ""
            check = f"\n\nCheckpoint: {t['checkpoint']}" if t["checkpoint"] else ""
            if t["model"] and t["model"] != run.cfg.worker_model:
                check += f"\n\nModel: {config.short(t['model'])}"
            tasks.append(
                f"## `{t['id']}`: {t['title']}{after}\n\n{t['brief']}\n\nVerify: {t['verify']}{check}"
            )
        parts += [
            "# The plan\n\n"
            + (
                "The user gave this plan with the task"
                if run.db.get_meta("plan_from") == "user"
                else "The planner drafted this plan"
            )
            + " and its first tasks have started. It is yours now.",
            f"Goal: {run.db.get_meta('goal')}",
            f"Done when: {run.db.get_meta('done_when')}",
            *tasks,
            _store(run),
            "End your turn to wait for results, unless you see something in the plan to fix first.",
        ]
    return "\n\n".join(parts)


def _store(run: Run) -> str:
    return f"# The store\n\n{run.store.describe()}"


def _gaps(task: sqlite3.Row) -> str:
    """For a task its owner accepted with something missing: what, as its reviewer confirmed."""
    if task["status"] != "done" or not task["gaps"]:
        return ""
    return (
        "\n\nIts owner accepted it with this missing, as its reviewer confirmed. Work with what exists and "
        f"don't assume the rest:\n{task['gaps']}"
    )


def _ruling(task: sqlite3.Row) -> str:
    """For a checkpoint that is settled: the question, its reviewer's answer and what its owner ruled."""
    if not task["checkpoint"] or task["status"] != "done":
        return ""
    rulings = [
        d
        for d in json.loads(task["decisions"] or "[]")
        if d.startswith("Ruling on the checkpoint: ")
    ]
    said = rulings[-1].removeprefix("Ruling on the checkpoint: ") if rulings else "(none recorded)"
    return (
        f"\n\nIt was a checkpoint for the tasks after it. The question: {task['checkpoint']}\n"
        f"Its reviewer's answer: {task['holds'] or 'not given'}.\nWhat its owner ruled: {said}"
    )


def checkpoint_result(run: Run, task: sqlite3.Row) -> str:
    """To the owner of a checkpoint whose work was reviewed and found right: the answer, and what is asked of it."""
    tid = task["id"]
    waiting = [
        t["id"]
        for t in run.db.children(task["parent"])
        if t["status"] == "pending" and tid in json.loads(t["blocked_by"])
    ]
    if task["holds"] == "yes":
        ask = "If the plan still stands, call `decide` with accept true and say so in `note`."
    else:
        ask = (
            "The answer is not a clear yes, so the tasks that wait would build on something that did not hold. "
            "Change the plan first with `plan`: cancel or redefine the tasks that wait, add others, or settle "
            "for a smaller result that what was found does support. Then call `decide` with accept true and say "
            "in `note` what you changed. Going on with the plan unchanged needs a reason you would give the "
            "user, and that reason goes in `note`."
        )
    return (
        f"Checkpoint `{tid}` ({task['title']}) was reviewed and its work is right. The tasks blocked by it rest on "
        f"this question:\n\n{task['checkpoint']}\n\nThe reviewer's answer: {task['holds']}.\n\nThe reviewer's "
        f"findings:\n{task['findings']}\n\nIts report:\n{task['summary']}\n\nIts files are in /task/work/{tid}/."
        f"\n\nBlocked by it: {', '.join(waiting) or 'no task'}. Nothing blocked by it starts until you rule. {ask} "
        "You can also send it back (accept false) with a different method to try."
    )


def worker_first(run: Run, task: sqlite3.Row) -> str:
    parts = [
        identity(task["id"], "worker"),
        f"# The goal of the whole team\n\n{run.db.get_meta('goal')}",
        f"# Your task: {task['title']}\n\n{task['brief']}",
        f"# How your work will be checked\n\n{task['verify']}",
    ]
    owner = task["parent"] or "lead"
    if task["checkpoint"]:
        parts.append(
            f"# Your task is a checkpoint\n\nThe tasks after yours rest on this question:\n\n{task['checkpoint']}"
            f"\n\nThey do not start until `{owner}` has read your result. So test it for real and report the "
            "answer plainly, with the numbers behind it. A clear no is a good result here: it saves the work that "
            "would have been built on it. A yes obtained by adjusting the result or the test is the worst one."
        )
    from .plan import depth

    if depth(task["id"]) < run.cfg.max_depth:
        split = "You may split it into sub-tasks if it is too much for one agent."
        mine = run.task_model(task["id"])
        if mine != run.cfg.worker_model:
            names = ", ".join(f"`{config.short(m)}`" for m in run.cfg.task_models(mine))
            split += (
                f" You run on {config.short(mine)}; a sub-task runs on {config.short(run.cfg.worker_model)} "
                f"unless you give it a `model` ({names})."
            )
    else:
        split = "It can't be split into sub-tasks."
    if task["parent"]:
        parent = run.db.task(task["parent"])
        parts.insert(2, f"# The task yours is a piece of: `{parent['id']}`, {parent['title']}")
    parts.append(
        f"This task was given to you by `{owner}`: that is who to ask, and who gets your report. {split}"
    )
    blockers = [run.db.task(b) for b in json.loads(task["blocked_by"])]
    if blockers:
        lines = ["# Reports of the tasks yours builds on"]
        for b in blockers:
            lines.append(
                f"## `{b['id']}`: {b['title']}\n\n{b['summary']}{_gaps(b)}{_ruling(b)}\n\n"
                f"Its files are in /task/work/{b['id']}/."
            )
        parts.append("\n\n".join(lines))
    parts.append(_store(run))
    if run.budget.percent >= config.NOTICES[0] and not run.budget.winding_down:
        parts.append(f"The run has used {_budget(run)}. {WORTH_MOST}")
    return "\n\n".join(parts)


def _handed_in(task: sqlite3.Row) -> list[str]:
    """What a reviewer is shown of a task's latest report, and what its owner ruled since the brief."""
    report = task["summary"] or "(empty)"
    if task["how"]:
        report += f"\n\nHow it was done, according to the worker:\n{task['how']}"
    return [
        f"# The worker's report\n\n{report}",
        *(
            [
                "# Decisions by the task's owner since the brief\n\n"
                + "\n".join(f"- {d}" for d in json.loads(task["decisions"]))
            ]
            if task["decisions"]
            else []
        ),
        *(
            [
                f"# What an earlier review found missing\n\n{task['gaps']}\n\nThe owner then sent the task back with "
                "the latest decision above."
            ]
            if task["gaps"]
            else []
        ),
    ]


def _agreeing(run: Run, task: sqlite3.Row) -> list[str]:
    """The keys where a record of the task and a record read at another source agree."""
    found = run.store.agreeing(task["id"])
    return [f"{AGREEING}\n\n{listed(found)}"] if found else []


def _copies(run: Run, task: sqlite3.Row) -> list[str]:
    """How many records of the task point at a copy of what was read, and how many have none."""
    have, without = run.store.copied(task["id"])
    if not have:
        return []
    return [COPIES.format(have=have) + (COPIES_MISSING.format(without=without) if without else "")]


def _derived(run: Run, task: sqlite3.Row) -> list[str]:
    """The derived records of the task, each beside the inputs it names."""
    found = run.store.derived_of(task["id"])
    return [f"{DERIVED}\n\n{listed_derived(found)}"] if found else []


def _personal(run: Run, task: sqlite3.Row) -> list[str]:
    """The records of the task that hold what looks like personal data, and were kept."""
    found = run.store.personal_of(task["id"])
    return [f"{PERSONAL}\n\n{listed_personal(found)}"] if found else []


def _review_count(run: Run, task: sqlite3.Row) -> str:
    return (
        f"This is review {task['attempts']} of this task. Its work was sent back {task['fails']} times so far; "
        f"at {run.cfg.max_attempts} the task fails."
    )


def review_again(run: Run, task: sqlite3.Row) -> str:
    """To a task's reviewer, when the worker hands in again after its review."""
    return "\n\n".join(
        [
            f"The worker of `{task['id']}` handed in again. {_review_count(run, task)}",
            *_handed_in(task),
            *_agreeing(run, task),
            *_copies(run, task),
            *_derived(run, task),
            *_personal(run, task),
            "Check that each problem in your findings is fixed, and that the fixes are right: re-read what changed and "
            "re-run what it rests on. Where the worker says a finding is wrong or could not be met, check its reason. "
            "What you already checked and found right stands unless the worker changed it, so don't start the review "
            "over. A new problem counts only if the work doesn't meet `verify` because of it; anything smaller goes in "
            "`findings` as a remark, without failing the work. Then give your `verdict` again; in `findings`, say for "
            "each earlier problem whether it is fixed."
            + (
                " The task is a checkpoint: with `pass` or `partial`, give `holds` again."
                if task["checkpoint"]
                else ""
            ),
        ]
    )


def _checkpoint_review(task: sqlite3.Row) -> list[str]:
    if not task["checkpoint"]:
        return []
    return [
        f"# This task is a checkpoint\n\nThe tasks after it rest on this question:\n\n{task['checkpoint']}\n\n"
        "You give two separate answers. The `verdict` is about the work: was the test done properly and is "
        "what the report says true. `holds` is about the question: `yes`, `no` or `unclear`, from the result. "
        "Correct work that shows the answer is no gets `pass` with `holds: no`. Look hardest at how the test "
        "was set up: whether it could have come out the other way, whether the cases it was run on resemble "
        "the cases the later tasks will meet, and whether it beats the plainest alternative (a constant "
        "guess, last year's value). If the result only supports the question after being adjusted to do so, "
        "the answer is `no`."
    ]


def reviewer_first(run: Run, reviewer: str, task: sqlite3.Row, previous: str | None = None) -> str:
    parts = [
        identity(reviewer, "reviewer"),
        f"# The goal of the whole team\n\n{run.db.get_meta('goal')}",
        f"# The task under review: `{task['id']}`, {task['title']}\n\n{task['brief']}",
        f"# What to check\n\n{task['verify']}",
        *_checkpoint_review(task),
        *_handed_in(task),
        *(
            [
                f"# What the previous reviewer found\n\nIt could not continue, so the review is yours. The worker has "
                f"reworked the task since.\n\n{previous}"
            ]
            if previous
            else []
        ),
        *_agreeing(run, task),
        *_copies(run, task),
        *_derived(run, task),
        *_personal(run, task),
        f"The worker's files are in /task/work/{task['id']}/. The records it stored have "
        f'"_task": "{task["id"]}". {_review_count(run, task)}',
        _store(run),
    ]
    pieces = run.db.children(task["id"])
    if pieces:
        lines = [
            f"- `{t['id']}` ({t['status']}): {t['title']}"
            + (
                " (accepted by the worker with something missing: "
                + " ".join(t["gaps"].split())[:300]
                + ")"
                if t["status"] == "done" and t["gaps"]
                else ""
            )
            for t in pieces
        ]
        parts.insert(
            -2,
            "# Sub-tasks\n\nThe worker split this task. Each piece that is done was reviewed by itself; "
            "you check the whole, including what the pieces don't cover and how they were put "
            "together. Their files are in /task/work/<id>/.\n" + "\n".join(lines),
        )
    return "\n\n".join(parts)


def _final_tasks(run: Run) -> str:
    tasks = []
    for t in run.db.children(None):
        line = f"- `{t['id']}` ({t['status']}): {t['title']}"
        if t["status"] == "done" and t["summary"]:
            line += f"\n  Report: {t['summary'][:600]}"
            if t["gaps"]:
                line += f"\n  Accepted by the lead with this missing: {t['gaps'][:600]}"
            if t["checkpoint"]:
                line += "\n  " + " ".join(_ruling(t).split())[:900]
        elif t["status"] == "failed":
            line += f"\n  Failed: {(t['findings'] or '')[:400]}"
        tasks.append(line)
    return "# The tasks\n\n" + ("\n".join(tasks) or "(none)")


def final_first(
    run: Run, reviewer: str, deliverable: str, summary: str, previous: str | None = None
) -> str:
    parts = [
        identity(reviewer, "reviewer"),
        "You review the finished work of the whole team.",
        f"# The task the user gave\n\n{run.db.get_meta('task')}",
        f"# The goal the lead set\n\n{run.db.get_meta('goal')}",
        f"# What to check\n\n{run.db.get_meta('done_when')}",
        f"# The deliverable\n\n/task/deliverable/{deliverable}\n\nThe lead's summary:\n{summary}",
        _final_tasks(run),
        _store(run)
        + f"\n\nSignals logged (conflicting records): {run.store.signals}. Corrections logged "
        f"(records updated or deleted after they were stored): {run.store.changes}, in changes.jsonl.",
        "Check the deliverable against the store and the sources, not only against itself: a claim in it should "
        "trace to a record or a file. Check too that it is honest about what was not found.",
        "Check too that each conclusion it draws (anything no single record or source says by itself) says what "
        "was searched for against it and what came back, or why it could not be, and still stands given what came "
        "back.",
        "Check too that it keeps apart what a source says, what the team concluded and what is missing, and that "
        "each conclusion says how sure the team is with a word of the scale the system prompt gives (*If you are "
        "the lead*), as the deliverable gives that scale in its own language with each word's odds, and with no "
        "other word for how sure the team is. What a source is quoted as saying keeps its own words. Check against "
        "the records behind each conclusion that its word follows from them: a conclusion surer than its records "
        "allow is unsupported.",
        "Check too that it answers what the user asked. Where a checkpoint's answer (above) was `no` or `unclear`, "
        "see what the lead did about it: a deliverable that still presents as a result what the checkpoint showed "
        "does not work gets `fail`, however clearly it lists the weakness further down.",
        "Your verdict: `fail` when something the deliverable says is wrong, unsupported or contradicts itself, or "
        "when it hides something missing; the lead can fix that. `partial` when everything it says holds and it "
        "states plainly what is missing, but part of what was asked for could not be delivered: the user then "
        "decides what the result is worth. Something missing that the lead accepted on a task (above) is a reason "
        "for `partial`, never for `fail`, as long as the deliverable says it.",
    ]
    if previous:
        parts.insert(
            -2,
            "# What the previous final reviewer found\n\nIt could not continue, so the review is yours. "
            f"The lead has reworked the deliverable since.\n\n{previous}",
        )
    return "\n\n".join(parts)


def final_again(run: Run, n: int, deliverable: str, summary: str) -> str:
    """To the final reviewer, when the lead hands in again after its findings."""
    return "\n\n".join(
        [
            f"The lead handed in the deliverable again: /task/deliverable/{deliverable} (review {n} of at most "
            f"{run.cfg.max_final_reviews}).\n\nThe lead's summary:\n{summary}",
            _final_tasks(run),
            "Check that each problem in your findings is fixed, and that the fixes are right: re-read what changed and "
            "re-run what it rests on. What you already checked and found right stands unless the lead changed it, so "
            "don't start the review over. A new problem counts only if it makes something the deliverable says wrong, "
            "or is a conclusion added since your last review that doesn't say what was searched for against it (or "
            "why nothing could be), or doesn't say how sure the team is of it on the scale. "
            "Then give your `verdict` again; in `findings`, say for each earlier problem whether it is fixed.",
        ]
    )
