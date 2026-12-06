"""What each tool call does. Returns (text for the model, is_error, outcome).

An outcome ends the agent's assignment: a worker's report, a reviewer's verdict, the
lead's finish. Everything else returns None and the agent carries on.

`handle` checks that the agent's role may call the tool and passes the call on. The
tools that steer the work are here: `plan`, `send_message`, `post` and `decide`. Those
that hand an assignment in (`report`, `verdict`, `finish`) are in hand_in.py, and the
store's (`store_write`, `store_update`, `store_delete`) in store_tools.py.

A review has three results, and each goes to whoever can act on it: `pass` closes the
task; `fail` goes back to the worker, who can fix it; `partial` (right as far as it
goes, something asked for is missing, another try would not get it) goes to the task's
owner, who settles it with `decide`. Only `fail` counts against the task.

A task may be a checkpoint: it tests something the tasks blocked by it rest on. Its
reviewer also answers whether that holds (`holds`), and whatever the answer, the task
waits for its owner's ruling (`decide`) before anything blocked by it starts.
"""

from __future__ import annotations

import json
import logging
import sqlite3

from . import channels, plan, progress
from .config import MESSAGE_CHARS
from .db import OPEN
from .hand_in import _finish, _report, _verdict
from .outcome import Outcome, Result
from .run import Run
from .store_tools import _store_change, _store_write
from .tools import ALLOWED

log = logging.getLogger("taskswarm")

NOTE_MIN = 20


async def handle(run: Run, agent: str, closed: bool, name: str, inp: object) -> Result:
    row = run.db.agent(agent)
    role = row["role"]
    if name not in ALLOWED[role]:
        who = next((r for r, names in ALLOWED.items() if name in names), None)
        return (
            f"`{name}` is not for your role ({role})." + (f" It is for the {who}." if who else ""),
            True,
            None,
        )
    if not isinstance(inp, dict):
        return f"`{name}` needs an object as input.", True, None
    return await _HANDLERS[name](run, agent, row, closed, inp)


async def _plan(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    if row["role"] == "worker":
        if closed or run.db.task(agent)["status"] != "running":
            return "Your task is already handed in, so it can't be split now.", True, None
        ok, text = plan.apply(run, inp, owner=agent)
        if ok:
            text += (
                "\nYou own these sub-tasks: their reports come to you, not to the lead. End your turn to wait "
                "for them: you are woken the moment one settles, and waiting inside a command (`sleep`) only "
                "delays you. Your own report still has to cover the whole task."
            )
        return text, not ok, None
    planner = run.call_settings(agent)[0] if row["role"] == "planner" else ""
    ok, text = plan.apply(run, inp, planner=planner)
    if ok and row["role"] == "planner":
        return text + "\nThe lead takes it from here.", False, Outcome("planned")
    if ok:
        text += (
            "\nEnd your turn to wait: you are woken the moment a task settles. Waiting inside a command "
            "(`sleep`) only delays you."
        )
    return text, not ok, None


async def _send_message(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    to, body = inp.get("to"), inp.get("message")
    if not isinstance(body, str) or not body.strip():
        return "The message is empty.", True, None
    if len(body) > MESSAGE_CHARS:
        return (
            f"The message is too long ({len(body):,} > {MESSAGE_CHARS:,} characters). Put the detail in a file "
            "and say where it is.",
            True,
            None,
        )
    if to == agent:
        return "That's you.", True, None
    if not isinstance(to, str) or run.db.find_agent(to) is None:
        task = run.db.find_task(to) if isinstance(to, str) else None
        if task is not None:
            return (
                (
                    f"`{to}` hasn't started yet ({task['status']}), so nobody is there to read it. If you are the "
                    "lead, put it in the task's brief with `plan`."
                ),
                True,
                None,
            )
        names = ", ".join(f"`{a['id']}`" for a in run.db.agents())
        return f"There is no agent `{to}`. Agents so far: {names}.", True, None
    run.send(to, agent, body.strip())
    run.db.event(agent, "message", {"to": to, "chars": len(body)})
    # Only a task's owner can change what the task is. What the owner tells its worker is
    # kept on the task, so the reviewer checks the work against the brief as it now stands.
    task = run.db.find_task(to)
    if task is not None and task["status"] in OPEN and (task["parent"] or "lead") == agent:
        decisions = json.loads(task["decisions"] or "[]") + [body.strip()]
        run.db.update_task(to, decisions=json.dumps(decisions, ensure_ascii=False))
        return (
            (
                f"Sent to `{to}`. You own that task, so this is recorded on it as your decision and its reviewer "
                "will see it."
            ),
            False,
            None,
        )
    return f"Sent to `{to}`.", False, None


async def _post(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    text, is_error = channels.post(run, agent, inp.get("channel"), inp.get("text"))
    return text, is_error, None


async def _decide(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    """The owner of a task settles a partial review or a checkpoint: the task is done as it is, or its
    worker continues under a new decision. Until then nothing that is blocked by the task starts."""
    db = run.db
    owner = None if row["role"] == "lead" else agent
    if owner and (closed or db.task(agent)["status"] != "running"):
        return (
            "Your task is already handed in, so its sub-tasks are not yours to settle now.",
            True,
            None,
        )
    waiting = progress.undecided(run, owner)
    tid = inp.get("task")
    if owner and isinstance(tid, str) and not tid.startswith(owner + "."):
        tid = f"{owner}.{tid}"
    if tid not in waiting:
        task = db.find_task(tid) if isinstance(tid, str) else None
        if task is None or task["parent"] != owner:
            text = f"You have no task `{tid}`."
        else:
            text = (
                f"`{tid}` is {task['status']}; `decide` settles a task whose review ended in `partial`, or a "
                "checkpoint that passed review."
            )
        return (
            (
                text
                + (
                    f" Waiting for your decision: {', '.join(waiting)}."
                    if waiting
                    else " No task is waiting for your decision."
                )
            ),
            True,
            None,
        )
    accept = inp.get("accept")
    if not isinstance(accept, bool):
        return "`accept` must be true or false.", True, None
    note = plan._text(inp.get("note"))
    if len(note) > MESSAGE_CHARS:
        return f"`note` is too long ({len(note):,} > {MESSAGE_CHARS:,} characters).", True, None
    task = db.task(tid)
    if accept:
        fields: dict = {"status": "done"}
        if task["checkpoint"]:
            if len(note) < NOTE_MIN:
                return (
                    (
                        f"`{tid}` is a checkpoint, so `note` is needed: your ruling on its result, which the tasks "
                        "blocked by it are told. Say why the plan stands as it is, or how you changed it. If the "
                        "answer was not a clear yes and the plan should change, change it with `plan` first."
                    ),
                    True,
                    None,
                )
            fields["decisions"] = json.dumps(
                json.loads(task["decisions"] or "[]") + [f"Ruling on the checkpoint: {note}"],
                ensure_ascii=False,
            )
        if task["gaps"]:
            fields["gaps"] = task["gaps"] + (
                f"\n\nWhy `{agent}` accepted it like this: {note}" if note else ""
            )
        db.update_task(tid, **fields)
        db.event(agent, "decide", {"task": tid, "accept": True, "holds": task["holds"]})
        log.info(
            "task %s accepted by %s%s",
            tid,
            agent,
            " with something missing" if task["gaps"] else "",
        )
        run.wake.set()
        if not task["gaps"]:
            return (
                (
                    f"`{tid}` is done and your ruling is recorded on it: the tasks that build on it and the final "
                    "reviewer are told." + progress.what_next(run, owner)
                ),
                False,
                None,
            )
        return (
            (
                f"`{tid}` is done as delivered. What is missing stays recorded on it: the tasks that build on it and "
                "the final reviewer are told. Say it in what you hand in too."
                + progress.what_next(run, owner)
            ),
            False,
            None,
        )
    if run.budget.winding_down:
        return (
            (
                "The run's budget is used up, so the task can't go back to its worker. Accept it as delivered, or "
                "cancel it with `plan`, and say what is missing in what you hand in."
            ),
            True,
            None,
        )
    if len(note) < NOTE_MIN:
        return (
            (
                "`note` is missing: to send the task back, say what its worker should do instead. Asking for the "
                "same thing again gets the same result."
            ),
            True,
            None,
        )
    decisions = json.loads(task["decisions"] or "[]") + [note]
    db.update_task(tid, status="running", decisions=json.dumps(decisions, ensure_ascii=False))
    found = (
        f"What you delivered is right, but this is missing:\n\n{task['gaps']}"
        if task["gaps"]
        else f"It passed. Your task is a checkpoint, and its reviewer's answer to the question was `{task['holds']}`:"
        f"\n\n{task['findings']}"
    )
    run.send(
        tid,
        "system",
        f"Your report was reviewed. {found}\n\n"
        f"`{agent}`, who gave you the task, decided:\n\n{note}\n\nThat decision is now part of your task. "
        "Carry on from what you have and call `report` again. This did not count as a failed review.",
    )
    db.event(agent, "decide", {"task": tid, "accept": False})
    log.info("task %s sent back by %s with a decision", tid, agent)
    return (
        (
            f"`{tid}` goes back to its worker with your decision, which is recorded on the task: its next reviewer "
            "checks the work against it. End your turn to wait."
        ),
        False,
        None,
    )


_HANDLERS = {
    "plan": _plan,
    "send_message": _send_message,
    "post": _post,
    "store_write": _store_write,
    "store_update": _store_change("update"),
    "store_delete": _store_change("delete"),
    "report": _report,
    "decide": _decide,
    "verdict": _verdict,
    "finish": _finish,
}
