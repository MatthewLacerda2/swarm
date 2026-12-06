"""The store: what the team has found, in a structure decided before the work starts.

The lead declares collections and their fields in the plan. Every write goes through
the same gates (schema.py), so nothing lands in the store "make it up as we go". A
gate refuses the record and says why. A record with the key of a stored one is kept
when it gives the same value (its collection's `value` fields) from another source: a
confirmation, stored as a record of its own (observations.py). Given again by the same
source, it is already there, and the writer is told which of its own fields, if any,
were not kept. With another value it is a conflict, which is a signal: the stored one
is kept, and the new one is written to signals.jsonl for the lead and the reviewers.

A stored record can be corrected or removed (`change`, in corrections.py), by whoever
the caller says may. A record of a derived collection names what it was computed from,
and the records it names must be stored (derivations.py). What looks like personal data
in a record is flagged, never refused (personal.py).

Records are plain JSON lines under <run>/store/<collection>.jsonl, read-only inside
the sandboxes at /task/store, so agents read them with any tool. What the orchestrator
stamps on each record, and which records hold the same value, is in observations.py.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .copies import Copies, StoreCopies
from .corrections import MAX_REASONS, StoreCorrections
from .derivations import StoreDerivations
from .observations import STAMPS, Group, digest, key, now, source
from .personal import Flags, StorePersonal, recognised, told
from .schema import StoreSchema, record_problem

REREAD = "read again at its source, later: the record keeps the later `retrieved`, and the copy read then"


@dataclass
class WriteResult:
    accepted: int = 0
    confirmed: int = 0  # of the accepted, those that gave a stored value from another source
    duplicates: int = 0
    conflicts: int = 0
    rejected: int = 0
    reasons: Counter = field(default_factory=Counter)
    examples: list[str] = field(default_factory=list)
    # of the duplicates, derived ones: the `_id` of the stored record that holds the key
    kept: list[int] = field(default_factory=list)
    # of the duplicates, those whose own fields (outside the key and the value) differ from the
    # stored record's: `_id` of the stored record -> the fields, which were not kept
    unkept: dict[int, list[str]] = field(default_factory=dict)
    flagged: list = field(default_factory=list)  # (`_id`, flags) of the accepted that look personal
    # of the records read again later and not stored by this write: (`_id`, what looks personal in the
    # `copy_at` the later reading brought, the record), told by the handler to whoever can act on it
    flagged_again: list[tuple[int, Flags, dict]] = field(default_factory=list)

    def refuse(self, problem: str, rec: object) -> None:
        self.rejected += 1
        self.reasons[problem] += 1
        if len(self.examples) < 3:
            self.examples.append(json.dumps(rec, ensure_ascii=False)[:300])

    def text(self, collection: str) -> str:
        lines = [
            f"{collection}: {self.accepted} accepted, {self.rejected} rejected, "
            f"{self.duplicates} already there, {self.conflicts} in conflict with an existing record."
        ]
        if self.confirmed:
            lines.append(
                f"{self.confirmed} of the accepted confirm a stored record: the same key and value, read at "
                "another source. Each is kept as a record of its own, so the value shows every source behind it."
            )
        if self.kept:
            ids = sorted(set(self.kept))
            shown = ", ".join(map(str, ids[:20])) + (" and more" if len(ids) > 20 else "")
            held = (
                f"record {shown} already holds"
                if len(ids) == 1
                else f"records {shown} already hold"
            )
            lines.append(
                f"{len(self.kept)} of those already there are derived: stored {held} the same key with the same "
                "value, and a derived key is one record, so the stored one keeps its own `inputs`, "
                "`method` and `assumptions` and nothing of the new one was kept. To give the stored one other "
                "inputs, use `store_update`."
            )
        if self.duplicates > len(self.kept):
            lines.append(
                "Already there: the same key and value from the same source. One source read twice is one "
                "record, which keeps the later `retrieved` and the copy read then (a change, logged in "
                "/task/store/changes.jsonl)."
            )
        if self.unkept:
            shown = "; ".join(
                f"record {i}: {', '.join(f'`{f}`' for f in fields)}"
                for i, fields in list(self.unkept.items())[:20]
            ) + (" and more" if len(self.unkept) > 20 else "")
            again = (
                "with the same key" if self.kept else "from the same source"
            )  # a derived one has none
            lines.append(
                f"Given again {again}, a record differs from the stored one outside the key and the value "
                f"({shown}): those fields were not kept, and the stored record keeps its own. If yours are "
                "right, correct the stored record with `store_update`."
            )
        if self.conflicts:
            lines.append(
                "A conflict is a record with the same key as a stored one and a different value. The stored "
                "one was kept, and the new one was written to /task/store/signals.jsonl instead. If the stored one is the "
                "wrong one, correct it with `store_update`; otherwise say so in your report."
            )
        if self.rejected:
            lines.append("Rejected (nothing was written for these):")
            lines += [f"- {n} x {reason}" for reason, n in self.reasons.most_common(MAX_REASONS)]
            lines += [f"  e.g. {e}" for e in self.examples[:3]]
        if self.flagged:
            head = f"{len(self.flagged)} of the accepted hold what looks like personal data, and were stored:"
            lines.append(told(self.flagged, head))
        return "\n".join(lines)


class Store(StoreSchema, StoreDerivations, StoreCopies, StoreCorrections, StorePersonal):
    def __init__(self, root: Path, data: Path | None = None) -> None:
        self.root, self.data = root, data  # data: the run's --data folder, for `data:` sources
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.schema: dict = {}
        path = root / "schema.json"
        if path.exists():
            self.schema = json.loads(path.read_text())
        # collection -> key tuple -> the records of that key
        self.keys: dict[str, dict[tuple, Group]] = {}
        self.counts: Counter = Counter()
        self.last_id: Counter = Counter()  # collection -> the highest `_id` given so far
        self.ids: dict[str, set[int]] = {}  # collection -> the `_id`s it holds now
        self.personal = {}
        self.signals = self.changes = 0
        for name in self.schema:
            self._load(name)
        for attr in ("signals", "changes"):
            log = root / f"{attr}.jsonl"
            if log.exists():
                with log.open() as f:
                    setattr(self, attr, sum(1 for _ in f))
        log = root / "changes.jsonl"
        if log.exists():  # a deleted record's number is never given again
            for line in log.read_text().splitlines():
                try:
                    entry = json.loads(line)
                    self.last_id[entry["collection"]] = max(
                        self.last_id[entry["collection"]], *entry["ids"]
                    )
                except ValueError, KeyError, TypeError:
                    continue
        self._sweep()  # a copy kept by a write that a crash cut short

    def _path(self, collection: str) -> Path:
        return self.root / f"{collection}.jsonl"

    def _records(self, name: str) -> Iterator[dict]:
        path = self._path(name)
        if not path.exists():
            return
        with path.open() as f:
            for line in f:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue  # a line cut short by a crash

    def _rewrite(self, name: str, records: Iterable[dict]) -> None:
        """Replace a collection's file in one step, so a reader sees the old file or the new one."""
        tmp = self.root / f".{name}.jsonl.tmp"
        with tmp.open("w") as out:
            for rec in records:
                out.write(json.dumps(rec, ensure_ascii=False) + "\n")
        os.replace(tmp, self._path(name))

    def _load(self, name: str) -> None:
        self.keys[name] = {}
        self.counts[name] = 0
        self.ids[name] = set()
        self.personal[name] = {}
        unnumbered = False
        for rec in self._records(name):
            self.counts[name] += 1
            if "_id" in rec:
                self.last_id[name] = max(self.last_id[name], rec["_id"])
                self.ids[name].add(rec["_id"])
            else:
                unnumbered = True
        if unnumbered:  # a store written before records were numbered, indexed once numbered

            def numbered() -> Iterator[dict]:
                for rec in self._records(name):
                    if "_id" not in rec:
                        self.last_id[name] += 1
                        rec = {**rec, "_id": self.last_id[name]}
                    yield rec

            self._rewrite(name, list(numbered()))
            return self._load(name)
        for rec in self._records(name):
            self._index(name, rec)
            if (k := key(self.schema[name], rec)) is not None:
                spec = self.schema[name]
                self.keys[name].setdefault(k, Group(digest(spec, rec))).add(spec, rec)

    # --- writes ----------------------------------------------------------------------

    def write(
        self,
        collection: str,
        records: Iterable[object],
        agent: str,
        task: str | None,
        copies: Copies | None = None,
    ) -> WriteResult:
        """Append the records that pass the gates. Raises KeyError for an unknown collection.
        `copies`: where the agent's copies of what it read are taken from (copies.py)."""
        spec = self.schema[collection]
        res = WriteResult()
        today = dt.datetime.now(dt.UTC).date()
        stamp = now()
        later: dict[int, dict] = {}  # a record read again at its source -> the later reading
        with self.lock:
            with (
                self._path(collection).open("a") as out,
                (self.root / "signals.jsonl").open("a") as sig,
            ):
                for rec in records:
                    given = copy = None
                    if isinstance(rec, dict):
                        rec = {k: v for k, v in rec.items() if k not in STAMPS}
                        given = rec.pop("copy", None)
                    problem = record_problem(rec, spec, today, self.data, self.ids)
                    if not problem and copies and isinstance(rec, dict):
                        problem, copy = self._copy_problem(rec, spec, given, None, copies)
                    if problem:
                        res.refuse(problem, rec)
                        continue
                    assert isinstance(rec, dict)  # record_problem refuses anything else
                    k = key(spec, rec)
                    group = self.keys[collection].get(k) if k is not None else None
                    stamped = rec | {
                        "_id": self.last_id[collection] + 1,
                        "_by": agent,
                        "_task": task,
                        "_at": stamp,
                    }
                    if group is not None and group.digest != digest(spec, rec):
                        res.conflicts += 1
                        self.signals += 1
                        sig.write(
                            json.dumps(
                                {
                                    "kind": "conflict",
                                    "collection": collection,
                                    "key": list(k or ()),
                                    "not_stored": stamped,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                        continue
                    if group is not None and (seen := group.sources.get(source(rec))):
                        sid, was = seen
                        reading = {}  # what the stored record takes from a later reading
                        if rec.get("retrieved") and (was is None or rec["retrieved"] > was):
                            reading = {"retrieved": rec["retrieved"]}
                            if (
                                copy and copies
                            ):  # the date goes with the copy read then, or not at all
                                if problem := self._keep(copy, copies):
                                    res.refuse(problem, rec)
                                    continue
                                reading |= {"_copy": copy.name, "copy_at": rec["copy_at"]}
                        res.duplicates += 1
                        if differ := group.differs(spec, rec):
                            fields = res.unkept.setdefault(sid, [])
                            fields += [f for f in differ if f not in fields]
                        if spec.get("derived"):
                            res.kept.append(sid)
                        if reading:
                            later[sid] = reading
                            group.sources[source(rec)] = (sid, rec["retrieved"])
                        continue
                    if copy and copies:
                        if problem := self._keep(copy, copies):
                            res.refuse(problem, rec)
                            continue
                        stamped["_copy"] = copy.name
                    out.write(json.dumps(stamped, ensure_ascii=False) + "\n")
                    if flags := self._index(collection, stamped):
                        res.flagged.append((stamped["_id"], flags))
                    self.last_id[collection] += 1
                    self.ids[collection].add(self.last_id[collection])
                    if k is not None:
                        if group is None:
                            group = self.keys[collection][k] = Group(digest(spec, rec))
                        else:
                            res.confirmed += 1
                        group.add(spec, stamped)
                    self.counts[collection] += 1
                    res.accepted += 1
            if (
                later
            ):  # a change like any other: stamped, and logged with the task that read it again
                edited = {"_edited_by": agent, "_edited_at": stamp}
                whose: dict[int, dict] = {}  # each record read again, as rewritten

                def rewritten(r: dict) -> dict:
                    if r.get("_id") not in later:
                        return r
                    whose[r["_id"]] = r = r | later[r["_id"]] | edited
                    return r

                self._rewrite(collection, map(rewritten, self._records(collection)))
                with (self.root / "changes.jsonl").open("a") as log:
                    entry = {
                        "at": stamp,
                        "by": agent,
                        "task": task,
                        "collection": collection,
                        "action": "update",
                        "ids": sorted(later),
                        "reason": REREAD,
                        "fields": sorted({f for v in later.values() for f in v}),
                    }
                    log.write(json.dumps(entry, ensure_ascii=False) + "\n")
                self.changes += 1
                self._sweep()  # the copies of the earlier readings
                # The later reading's `copy_at` is new content: indexed as a reload would. A record
                # stored by this same write is told once, with what it holds now; another, only
                # for what the later reading brought.
                self._load(collection)
                now_flags = self.personal.get(collection, {})
                res.flagged = [
                    (i, now_flags[i][1] if i in now_flags else f) for i, f in res.flagged
                ]
                first = {i for i, _ in res.flagged}
                for i in sorted(later):
                    brought = recognised({"copy_at": later[i].get("copy_at")})
                    if i not in first and brought and i in whose:
                        res.flagged_again.append((i, brought, whose[i]))
        return res

    # --- reads -----------------------------------------------------------------------

    def agreeing(self, task: str) -> list[tuple[str, tuple, list[dict]]]:
        """The keys read at more than one source that hold a record of `task` or of its
        sub-tasks: for each, the collection, the key and its records in the order stored."""

        def ours(rec: dict) -> bool:
            by = str(rec.get("_task") or "")
            return by == task or by.startswith(task + ".")

        out = []
        with self.lock:
            for name, groups in self.keys.items():
                shared = {k for k, g in groups.items() if len(g.sources) > 1}
                found: dict[tuple, list[dict]] = {}
                for rec in self._records(name) if shared else ():
                    if (k := key(self.schema[name], rec)) in shared:
                        found.setdefault(k, []).append(rec)
                out += [(name, k, recs) for k, recs in found.items() if any(map(ours, recs))]
        return out
