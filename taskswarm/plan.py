"""The plan: the goal, how the finished work is checked, the store's structure, and the
tasks with their dependencies. The dependency graph is the schedule: a task starts
when every task it is blocked by has passed review.

The lead owns the plan. A worker may split its own task into sub-tasks, which makes
it the owner of those. What keeps that from running away:

  - depth: a sub-task can't be split again (`max_depth`);
  - width: one task splits into at most `max_subtasks` pieces, and never into one;
  - money: a sub-team spends its parent task's budget, so splitting buys parallel
    work and fresh memories, never more budget (`Budget.tree_left`), save the calls
    its members have in flight at once, which may pass it by their worst cases;
  - scope: only the lead sets the goal, `done_when` and the store's structure;
  - accountability: the parent hands in its own report for the whole task, and can't
    until its sub-tasks are settled.

`apply` is the only way the plan changes. It checks the whole change first and
writes nothing if any check fails, and its message names every problem and what to
do about it. Where the plan stands (what can start, what waits for a decision) is
read in progress.py.
"""

from __future__ import annotations

import json
import logging
import re
import time

from . import config
from .db import OPEN
from .progress import overview
from .run import Run
from .tools import TOOLS

log = logging.getLogger("taskswarm")

ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
RESERVED = {"lead", "final", "system", "planner"}
REVIEW_RE = re.compile(r"^review\d*$")
MIN_BRIEF = 100
MIN_VERIFY = 20
MIN_CHECKPOINT = 20
STARTED = ("running", "reviewing", "partial", "held", "done", "failed")


# The names of `plan`'s parameters, a task's included: what a text that swallowed the next
# parameter of a badly written call says it was meant to set.
_PLAN = next(t for t in TOOLS if t["name"] == "plan")["input_schema"]["properties"]
PARAMETERS = set(_PLAN) | set(_PLAN["tasks"]["items"]["properties"])
_SWALLOWED = re.compile(r'<parameter name="([a-z_]+)"')


def _markup(inp: dict) -> list[str]:
    """Every text of a `plan` call that opens one of `plan`'s parameters inside it. A model sometimes
    writes a call so that one parameter's text swallows the ones after it, which then never arrive
    (fleet-3: a `done_when` of 4,548 characters held `</done_when>` and `<parameter name="collections">`).
    The opening is the marker, not the closing tag: a title or a description may name a tag of the
    same name in prose ("the page's <title>...</title>"). One check for every text of the call: the
    goal, `done_when`, a task's fields, a collection's."""
    problems: list[str] = []

    def walk(value: object, key: str, path: list[str]) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                walk(v, str(k), [*path, str(k)])
        elif isinstance(value, list):
            for i, v in enumerate(value):
                tid = v.get("id") if isinstance(v, dict) else None
                item = f"[{i}]"
                if path == ["tasks"]:
                    item = f"task `{tid}`" if isinstance(tid, str) else f"tasks[{i}]"
                walk(v, key, [*path, item])
        elif isinstance(value, str):
            swallowed = list(dict.fromkeys(n for n in _SWALLOWED.findall(value) if n in PARAMETERS))
            if not swallowed:
                return
            task = path[1] if path[0] == "tasks" and len(path) > 2 else ""
            name = "".join(p if p.startswith("[") else f".{p}" for p in path[2 if task else 0 :])
            where = f"{task}: `{name[1:]}`" if task else f"`{name[1:]}`"
            names = ", ".join(f"`{n}`" for n in swallowed)
            were = "was" if len(swallowed) == 1 else "were"
            problems.append(
                f"{where} carries the markup of a tool call: {names} {were} written inside its text and "
                f"did not arrive. Send each parameter as its own, with only its own text in `{key}`."
            )

    walk(inp, "", [])
    return problems


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def depth(task_id: str) -> int:
    return task_id.count(".") + 1


def apply(run: Run, inp: dict, owner: str | None = None, planner: str = "") -> tuple[bool, str]:
    """Apply a `plan` call. `owner` is None for the lead, or the id of the task a worker is splitting.
    `planner` is the model of the planner whose plan this is: its acceptance (`planned_by`) is
    written with the plan, so a run killed right after still knows the planner is done.

    Returns (ok, message for the caller).
    """
    db, cfg = run.db, run.cfg
    if inp.get("tasks") and run.budget.winding_down:
        return False, (
            "Nothing was changed: the run's budget is used up, so no new task can start. Hand in what "
            "exists and say what is missing."
        )
    problems: list[str] = _markup(inp)
    prefix = f"{owner}." if owner else ""

    def full(name: str) -> str:
        """A sub-task may be named `x` or `<owner>.x`."""
        return name if name.startswith(prefix) else prefix + name

    goal, done_when = db.get_meta("goal"), db.get_meta("done_when")
    collections = inp.get("collections") or {}
    if owner:
        if depth(owner) >= cfg.max_depth:
            if cfg.max_depth == 1:
                why = "in this run only the lead splits work"
            else:
                why = f"your task is already a piece of `{owner.rsplit('.', 1)[0]}`, and a piece can't be split again"
            return False, (
                f"Nothing was changed: {why}. Do the task yourself. If it is too big for one agent, hand "
                "in what you managed and say in the report what is left."
            )
        if _text(inp.get("goal")) or _text(inp.get("done_when")) or collections:
            problems.append(
                "only the lead sets the goal, `done_when` and the store's collections. If your task "
                "needs a new collection or field, ask `lead` with `send_message`."
            )
            collections = {}
    else:
        goal = _text(inp.get("goal")) or goal
        done_when = _text(inp.get("done_when")) or done_when
        if not goal:
            problems.append(
                "`goal` is missing: say in a sentence or two what the finished work is."
            )
        if not done_when:
            problems.append(
                "`done_when` is missing: say what a reviewer who has only the deliverable and the store "
                "should check to decide the goal is met."
            )
        problems += run.store.merge_problems(collections)

    existing = {t["id"]: dict(t) for t in db.tasks()}
    tasks = {tid: t | {"blocked_by": json.loads(t["blocked_by"])} for tid, t in existing.items()}
    touched: list[str] = []

    cancel_in = inp.get("cancel") or []
    if not isinstance(cancel_in, list) or any(not isinstance(c, str) for c in cancel_in):
        problems.append("`cancel` must be a list of task ids.")
        cancel_in = []
    cancel = [full(c) for c in cancel_in]
    for tid in cancel:
        if tid not in tasks or tasks[tid]["parent"] != owner:
            problems.append(f"cancel: you have no task `{tid}`.")
        elif tasks[tid]["status"] not in OPEN:
            problems.append(f"cancel: `{tid}` is already {tasks[tid]['status']}; leave it out.")
        else:
            tasks[tid]["status"] = "cancelled"
    # What was split off a cancelled task goes with it.
    cascade = [
        t["id"] for c in cancel if c in existing for t in db.descendants(c) if t["status"] in OPEN
    ]
    for tid in cascade:
        tasks[tid]["status"] = "cancelled"

    new = inp.get("tasks") or []
    if not isinstance(new, list):
        problems.append("`tasks` must be a list.")
        new = []
    for i, t in enumerate(new):
        if not isinstance(t, dict):
            problems.append(f"tasks[{i}] must be an object.")
            continue
        tid = full(t["id"]) if isinstance(t.get("id"), str) else ""
        name = tid[len(prefix) :]
        if not ID_RE.match(name) or name in RESERVED or REVIEW_RE.match(name):
            problems.append(
                f"tasks[{i}]: `id` must be 1-24 of a-z, 0-9 and -, starting with a letter, and not one of "
                f"{sorted(RESERVED)} or `review`."
            )
            continue
        where = f"task `{tid}`"
        if tid in touched:
            problems.append(f"{where} appears twice in this call.")
            continue
        if tid in cancel:
            problems.append(f"{where} is both cancelled and defined in this call; pick one.")
            continue
        if tid in existing and existing[tid]["status"] in STARTED + ("cancelled",):
            problems.append(
                f"{where} already exists and is {existing[tid]['status']}, so it can't be redefined. "
                "Give the new work a new id."
            )
            continue
        title, brief, verify = _text(t.get("title")), _text(t.get("brief")), _text(t.get("verify"))
        if not title:
            problems.append(f"{where}: `title` is missing.")
        if len(brief) < MIN_BRIEF:
            problems.append(
                f"{where}: the brief is too short to stand alone ({len(brief)} characters). The brief is "
                "all the worker knows: say what to produce, what is already known or ruled out, and "
                "where the output goes."
            )
        if len(verify) < MIN_VERIFY:
            problems.append(
                f"{where}: `verify` is missing or too short. Say how a reviewer who hasn't seen the work "
                "can check it. A piece that can't be checked isn't ready to hand out."
            )
        blocked_by = t.get("blocked_by") or []
        if not isinstance(blocked_by, list) or any(not isinstance(b, str) for b in blocked_by):
            problems.append(f"{where}: `blocked_by` must be a list of task ids.")
            blocked_by = []
        checkpoint = _text(t.get("checkpoint"))
        if t.get("checkpoint") and len(checkpoint) < MIN_CHECKPOINT:
            problems.append(
                f"{where}: `checkpoint` must say, as a question with a yes or no answer, what the tasks "
                'blocked by it rest on ("Can X be estimated better than a plain guess?"). Leave it '
                "out if the task is not a checkpoint."
            )
        model = None
        if t.get("model"):
            # No one hands work to a stronger model than its own: the lead's tasks at most the lead's
            # model, a worker's sub-tasks at most that worker's.
            mine = run.task_model(owner) if owner else cfg.lead_model
            allowed = cfg.task_models(mine)
            model = config.resolve_model(t["model"]) if isinstance(t["model"], str) else ""
            if model not in allowed:
                names = ", ".join(f"`{config.short(m)}`" for m in allowed)
                if model in config.RANK and config.RANK.index(model) > config.RANK.index(mine):
                    why = f"it is stronger than your own ({config.short(mine)}), and no one hands work to a stronger model"
                elif model in config.MODELS:
                    why = (
                        f"an agent's budget (US$ {cfg.agent_budget:.2f}) does not cover a few of its calls "
                        f"(up to US$ {config.worst_call(model, cfg.max_tokens):.2f} each)"
                    )
                else:
                    why = "it is not a model this run knows"
                problems.append(
                    f"{where}: `model` can't be `{t['model']}`: {why}. You can give a task: {names}. "
                    f"Leave `model` out for the default ({config.short(cfg.worker_model)})."
                )
                model = None
        tasks[tid] = {
            "id": tid,
            "parent": owner,
            "title": title,
            "brief": brief,
            "verify": verify,
            "blocked_by": blocked_by,
            "status": "pending",
            "checkpoint": checkpoint or None,
            "model": model,
        }
        touched.append(tid)
    for tid in touched:
        # `x` means the owner's own `<owner>.x`; a name that only exists elsewhere is kept, to be refused below.
        names = [
            b if full(b) not in tasks and b in tasks else full(b) for b in tasks[tid]["blocked_by"]
        ]
        tasks[tid]["blocked_by"] = list(dict.fromkeys(names))

    live = {tid: t for tid, t in tasks.items() if t["status"] != "cancelled"}
    for tid, t in live.items():
        if t["status"] != "pending" or t["parent"] != owner:
            continue
        for b in t["blocked_by"]:
            if b == tid:
                problems.append(f"task `{tid}` is blocked by itself.")
            elif b not in tasks:
                problems.append(f"task `{tid}` is blocked by `{b}`, which doesn't exist.")
            elif tasks[b]["parent"] != owner:
                problems.append(
                    f"task `{tid}` is blocked by `{b}`, which is not one of your tasks. A task can only "
                    "wait for tasks planned next to it."
                )
            elif tasks[b]["status"] == "cancelled":
                problems.append(
                    f"task `{tid}` is blocked by `{b}`, which is cancelled. Define `{tid}` again with a "
                    "new `blocked_by`, or cancel it too."
                )
            elif tasks[b]["status"] == "failed" and tid in touched:
                problems.append(
                    f"task `{tid}` is blocked by `{b}`, which failed and will never unblock it. Point it "
                    "at the task that replaces it."
                )
    if cycle := _cycle(live):
        problems.append("the tasks block each other in a circle: " + " -> ".join(cycle) + ".")
    if len(live) > cfg.max_tasks:
        problems.append(f"the run would have {len(live)} tasks; the limit is {cfg.max_tasks}.")
    if owner:
        mine = [t for t in live.values() if t["parent"] == owner]
        if len(mine) > cfg.max_subtasks:
            problems.append(
                f"your task would have {len(mine)} sub-tasks; the limit is {cfg.max_subtasks}. Group "
                "them, or do some yourself."
            )
        if len(mine) == 1:
            problems.append(
                "a task can't be split into one piece: that only hands your task to someone else. Split "
                "it into pieces that can be worked and checked separately, or do it yourself."
            )

    if problems:
        return False, "Nothing was changed. Fix these and call `plan` again:\n" + "\n".join(
            f"- {p}" for p in problems
        )

    now = time.time()
    seq = max((t["seq"] for t in existing.values()), default=0)
    with db.transaction():
        if not owner:
            db.set_meta("goal", goal)
            db.set_meta("done_when", done_when)
        if planner:
            db.set_meta("planned_by", planner)
        for tid in cancel + cascade:
            db.update_task(tid, status="cancelled")
        for tid in touched:
            t = tasks[tid]
            if tid in existing:
                db.update_task(
                    tid,
                    title=t["title"],
                    brief=t["brief"],
                    verify=t["verify"],
                    blocked_by=json.dumps(t["blocked_by"]),
                    checkpoint=t["checkpoint"],
                    model=t["model"],
                )
            else:
                seq += 1
                db.execute(
                    "INSERT INTO tasks(id, parent, seq, title, brief, verify, blocked_by, status, checkpoint, model,"
                    " created, updated) VALUES(?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                    (
                        tid,
                        owner,
                        seq,
                        t["title"],
                        t["brief"],
                        t["verify"],
                        json.dumps(t["blocked_by"]),
                        t["checkpoint"],
                        t["model"],
                        now,
                        now,
                    ),
                )
    if collections:
        run.store.merge(collections)
    db.event(
        owner or "lead",
        "plan",
        {"tasks": touched, "cancel": cancel + cascade, "collections": sorted(collections)},
    )
    log.info(
        "plan%s: %d tasks defined, %d cancelled, %d collections",
        f" of {owner}" if owner else "",
        len(touched),
        len(cancel) + len(cascade),
        len(collections),
    )
    run.wake.set()
    return True, "Plan saved.\n" + overview(run, owner)


def _cycle(tasks: dict[str, dict]) -> list[str] | None:
    state: dict[str, int] = {}

    def visit(tid: str, path: list[str]) -> list[str] | None:
        if state.get(tid) == 2:
            return None
        if state.get(tid) == 1:
            return path[path.index(tid) :] + [tid]
        state[tid] = 1
        for b in tasks[tid]["blocked_by"]:
            if b in tasks and (found := visit(b, path + [tid])):
                return found
        state[tid] = 2
        return None

    for tid in tasks:
        if found := visit(tid, []):
            return found
    return None


def give(run: Run, inp: object) -> tuple[bool, str]:
    """Start a run from a plan the user wrote. It passes the same gates as a plan an agent sets, no
    planner is called, and the lead owns it from the first minute."""
    if not isinstance(inp, dict):
        return (
            False,
            "The plan must be a JSON object with `goal`, `done_when`, and usually `collections` and `tasks`.",
        )
    ok, text = apply(run, inp)
    if ok:
        run.db.set_meta("planner_done", True)
        run.db.set_meta("plan_from", "user")
        run.db.event(None, "plan_given", {"tasks": [t.get("id") for t in inp.get("tasks") or []]})
    return ok, text
