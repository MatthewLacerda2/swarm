"""The store's tools: `store_write` adds records, given in the call or as a JSON Lines
file in the agent's own folder, and `store_update` and `store_delete` correct them. A
record may be changed by the agent that wrote it, by the owner of the task that wrote
it, or by the lead. The checks every record passes are in schema.py, and the store
itself, which applies a change whole or not at all, in store.py.

When a change touches records that derived records were computed from, the derived
records stay, and whoever owns the task that wrote each is told (`_flag_derived`).

A record read at a web page names the copy of what was read, a file in the writing
agent's folder (`copy`), which is read through safeio for the store to keep (`_copies`,
copies.py).
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from collections.abc import Iterator

from . import safeio
from .config import MESSAGE_CHARS
from .copies import MB, Copies, Refused
from .corrections import derived_list
from .db import Json
from .outcome import Handler, Result
from .personal import Flags, told
from .run import Run
from .safeio import _own_file
from .store import WriteResult

REASON_MIN = 10
CUT = "... (cut here: the whole reason is in /task/store/changes.jsonl)"


def _jsonl(fd: int, bad: list[int]) -> Iterator[Json]:
    with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as f:
        for n, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except ValueError:
                bad.append(n)
                yield None


async def _store_write(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
    collection = inp.get("collection")
    if not isinstance(collection, str) or collection not in run.store.schema:
        have = ", ".join(f"`{c}`" for c in run.store.schema) or "none yet"
        return (
            (
                f"There is no collection `{collection}` (collections: {have}). Only the lead can add one, with "
                "`plan`; ask with `send_message` if the task needs it."
            ),
            True,
            None,
        )
    records, path = inp.get("records"), inp.get("path")
    if (records is None) == (path is None):
        return "Give either `records` or `path`, not both.", True, None
    task = row["task"]
    bad_lines: list[int] = []
    if path is not None:
        try:
            root, rel = _own_file(run, agent, path)
            fd = safeio.open_beneath(root, rel)
        except safeio.UnsafePath as e:
            return f"Can't read that file: {e}", True, None
        if os.fstat(fd).st_size > run.cfg.import_max_mb * 1024 * 1024:
            os.close(fd)
            return f"The file is larger than {run.cfg.import_max_mb:,} MB; split it.", True, None
        source = _jsonl(fd, bad_lines)
    elif isinstance(records, list):
        source = iter(records)
    else:
        return "`records` must be a list of objects.", True, None
    res = await asyncio.to_thread(
        run.store.write, collection, source, agent, task, _copies(run, agent)
    )
    text = res.text(collection) + _flag_reread(run, agent, row, collection, res)
    if bad_lines:
        text += f"\n{len(bad_lines)} of the rejected lines are not valid JSON (first: line {bad_lines[0]})."
    run.db.event(
        agent,
        "store_write",
        {
            "collection": collection,
            "accepted": res.accepted,
            "rejected": res.rejected,
            "confirmed": res.confirmed,
            "duplicates": res.duplicates,
            "conflicts": res.conflicts,
            "unkept": len(
                res.unkept
            ),  # stored records whose own fields a reading again gave otherwise
            "flagged": len(res.flagged)
            + len(res.flagged_again),  # how many: what was recognised is never logged
        },
    )
    return text, res.accepted == 0 and res.rejected > 0, None


def _may_change(row: sqlite3.Row, agent: str, rec: dict) -> bool:
    """A record belongs to whoever wrote it. A task's owner may also change what its tasks
    wrote: the lead any record, a worker the records of its sub-tasks."""
    return (
        row["role"] == "lead"
        or rec.get("_by") == agent
        or str(rec.get("_task") or "").startswith(agent + ".")
    )


def _flag_reread(run: Run, agent: str, row: sqlite3.Row, collection: str, res: WriteResult) -> str:
    """What the writer is told about records it read again whose new `copy_at` looks
    personal: what to do about those it may change; for the others, that it was found and
    who was told, and their owners are sent what to do (`_owner`, as `_flag_derived`)."""
    mine = [(i, f) for i, f, rec in res.flagged_again if _may_change(row, agent, rec)]
    others: dict[str, list[tuple[int, Flags]]] = {}
    for i, f, rec in res.flagged_again:
        if not _may_change(row, agent, rec):
            others.setdefault(_owner(run, rec.get("_task")), []).append((i, f))
    text = ""
    if mine:
        head = (
            f"{len(mine)} of those already there were read again, and the `copy_at` you gave for them holds what "
            "looks like personal data:"
        )
        text += "\n" + told(mine, head)
    for owner, flagged in others.items():
        ids = ", ".join(str(i) for i, _ in flagged)
        which = f"Records {ids} were" if len(flagged) > 1 else f"Record {ids} was"
        text += (
            f"\n{which} read again, and the `copy_at` you gave, now stored, holds what looks like personal "
            f"data. Written under other tasks, so `{owner}` was told and decides."
        )
        head = (
            f"`{agent}` read again records of `{collection}` written under tasks you own, and the `copy_at` it "
            "gave for them, now stored, holds what looks like personal data:"
        )
        run.send(owner, "system", told(flagged, head))
    return text


def _store_change(action: str) -> Handler:
    """store_update and store_delete: the same picking, the same owners, the same log."""

    async def handler(run: Run, agent: str, row: sqlite3.Row, closed: bool, inp: dict) -> Result:
        collection = inp.get("collection")
        if not isinstance(collection, str) or collection not in run.store.schema:
            have = ", ".join(f"`{c}`" for c in run.store.schema) or "none yet"
            return f"There is no collection `{collection}` (collections: {have}).", True, None
        if row["role"] == "worker" and (closed or run.db.task(agent)["status"] != "running"):
            return (
                (
                    "Your task is handed in, so what it stored is what is being checked and can't change now. If the "
                    "review sends it back you can correct it then; otherwise tell `lead` what is wrong."
                ),
                True,
                None,
            )
        reason = inp.get("reason")
        if not isinstance(reason, str) or len(reason.strip()) < REASON_MIN:
            return (
                "`reason` is missing: say in a sentence why these records change. It is logged.",
                True,
                None,
            )
        ids, where, new_values = inp.get("ids"), inp.get("where"), inp.get("set")
        if (ids is None) == (where is None):
            return "Pick the records with either `ids` or `where`, not both.", True, None
        if ids is not None and not (
            isinstance(ids, list) and ids and all(type(i) is int for i in ids)
        ):
            return "`ids` must be a list of record numbers (the `_id` of each record).", True, None
        if where is not None and not (isinstance(where, dict) and where):
            return (
                (
                    "`where` must name at least one field and its value. To pick everything a task stored, use "
                    '{"_task": "<task id>"}.'
                ),
                True,
                None,
            )
        if action == "update" and not (isinstance(new_values, dict) and new_values):
            return "`set` must map at least one field to its new value.", True, None

        def may_change(rec: dict) -> bool:
            return _may_change(row, agent, rec)

        res = await asyncio.to_thread(
            run.store.change,
            collection,
            agent,
            may_change,
            reason.strip(),
            ids,
            where,
            new_values if action == "update" else None,
            _copies(run, agent),
        )
        run.db.event(
            agent,
            f"store_{action}",
            {
                "collection": collection,
                "changed": res.changed,
                "refused": bool(res.problems),
                "flagged": len(res.flagged),
            },
        )
        text = res.text(collection, action)
        if told := _flag_derived(run, agent, collection, action, reason.strip(), res.rested_on):
            text += (
                f" Told: {', '.join(f'`{t}`' for t in told)}, who own the tasks that wrote them."
            )
        return text, bool(res.problems), None

    return handler


def _flag_derived(
    run: Run, agent: str, collection: str, action: str, reason: str, rested: list[tuple[str, dict]]
) -> list[str]:
    """Tell whoever owns the task that wrote each derived record in `rested` that a record
    it was computed from changed: the nearest owner up the plan that can still change it
    (a worker whose task is running, else `lead`). Not the agent that made the change, nor
    about a record it wrote itself: it was told in the result. Returns who was told."""
    by_owner: dict[str, list[tuple[str, dict]]] = {}
    for name, rec in rested:
        if rec.get("_by") == agent:
            continue
        owner = _owner(run, rec.get("_task"))
        if owner != agent:
            by_owner.setdefault(owner, []).append((name, rec))
    done = "deleted" if action == "delete" else "updated"
    for owner, recs in by_owner.items():
        body = (
            f"`{agent}` {done} records of `{collection}` (reason: {{reason}}). These derived records were "
            f"computed from them, and stay as they are: {derived_list(recs)}. They were written under tasks you "
            "own. Check that they still hold: correct or delete those that don't, or have the task that wrote "
            "them do it."
        )
        room = MESSAGE_CHARS - len(body) + len("{reason}")
        said = (
            reason  # the whole reason is in the log: the message stays within one message's length
        )
        if len(said) > room:
            said = said[: max(room - len(CUT), 0)] + CUT
        run.send(owner, "system", body.replace("{reason}", said, 1))
    return list(by_owner)


def _owner(run: Run, task: str | None) -> str:
    """Who owns `task` and can still change what it stored: its parent's worker while that
    task is running, else the next one up, else `lead`."""
    row = run.db.find_task(task) if task else None
    parent = row["parent"] if row is not None else None
    while parent:
        up = run.db.find_task(parent)
        if up is None:
            break
        if up["status"] == "running" and run.db.find_agent(parent) is not None:
            return parent
        parent = up["parent"]
    return "lead"


def _copies(run: Run, agent: str) -> Copies:
    """Where `agent`'s copies are read from: its own folder, through safeio, so a link that
    leads out of it, or anything but a regular file, is refused, not followed."""

    def open_copy(path: str) -> int:
        try:
            return safeio.open_beneath(*_own_file(run, agent, path))
        except safeio.UnsafePath as e:
            raise Refused(
                f"`copy` {path} can't be read ({e}): give the path of a file you saved in your folder, "
                "not a link"
            ) from e

    return Copies(open_copy, run.cfg.copy_max_mb * MB, run.cfg.copies_max_mb * MB)
