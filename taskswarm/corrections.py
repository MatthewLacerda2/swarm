"""Correcting the store: a stored record updated or deleted, by whoever the caller says may.

The result has to pass the same gates as a new record (schema.py), the whole change is
applied or none of it, and the records of one key still agree and come from different
sources after it (observations.py). What was done to which records, by whom and why goes in
changes.jsonl. The old content is not kept there, so a record removed for holding
something it should not hold is really gone. The derived records that named a changed or
deleted record among their inputs stay as they are: the result and the log name them
(`rested_on`), so whoever owns them can check that they still hold (derivations.py).
A correction may give a record a new copy of what was read (`copy`), and the kept copies
no record points at any more after a change are deleted (copies.py).

The result names the updated records that hold what looks like personal data
(personal.py), as a write's does.

`StoreCorrections` is the part of Store that does it: it uses the Store's `schema`,
`lock`, `data`, `root`, `ids`, `changes`, `personal`, `_records`, `_rewrite`, `_load`,
`_resting_on`, `_copy_problem`, `_keep` and `_sweep`.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .copies import Copies, Copy
from .derivations import DERIVATION
from .observations import STAMPS, disagreements, norm, now
from .personal import Flags, told
from .schema import UNIVERSAL, record_problem

MAX_REASONS = 10


@dataclass
class ChangeResult:
    changed: int = 0
    problems: list[str] = field(default_factory=list)  # why nothing was changed
    # the derived records, by collection, that named a changed record among their inputs
    rested_on: list[tuple[str, dict]] = field(default_factory=list)
    yours: list[tuple[str, dict]] = field(default_factory=list)  # of those, the caller may change
    flagged: list[tuple[int, Flags]] = field(default_factory=list)  # updated, and look personal
    copies_gone: int = 0  # kept copies no record points at any more, deleted

    def text(self, collection: str, action: str) -> str:
        if self.problems:
            return "Nothing was changed:\n" + "\n".join(
                f"- {p}" for p in self.problems[: MAX_REASONS + 2]
            )
        done = "deleted" if action == "delete" else "updated"
        text = f"{collection}: {self.changed} records {done}. Logged in /task/store/changes.jsonl."
        if self.rested_on:
            text += (
                f"\n{len(self.rested_on)} derived records were computed from them, and stay as they are: "
                f"{derived_list(self.rested_on)}."
            )
        if self.yours:
            text += (
                f" Check that those you can change still hold ({derived_list(self.yours)}): correct or delete "
                "those that don't."
            )
        if self.flagged:
            head = f"{len(self.flagged)} of the updated records hold what looks like personal data:"
            text += "\n" + told(self.flagged, head)
        if self.copies_gone:
            text += (
                f"\n{self.copies_gone} kept copies that no record points at any more were deleted from "
                "/task/store/copies. A file saved in an agent's own folder is not touched."
            )
        return text


MAX_DERIVED_NAMED = 20


def derived_list(recs: list[tuple[str, dict]]) -> str:
    """`` `estimates` record 4 (task `t2`), ... ``: at most MAX_DERIVED_NAMED."""
    shown = ", ".join(
        f"`{name}` record {r.get('_id')} (task `{r.get('_task') or r.get('_by')}`)"
        for name, r in recs[:MAX_DERIVED_NAMED]
    )
    more = len(recs) - MAX_DERIVED_NAMED
    return shown + (f" and {more} more" if more > 0 else "")


class StoreCorrections:
    root: Path
    data: Path | None
    lock: threading.Lock
    schema: dict
    ids: dict[str, set[int]]
    changes: int
    personal: dict[str, dict[int, tuple[str | None, Flags]]]

    def _records(self, name: str) -> Iterator[dict]:
        raise NotImplementedError

    def _rewrite(self, name: str, records: Iterable[dict]) -> None:
        raise NotImplementedError

    def _load(self, name: str) -> None:
        raise NotImplementedError

    def _resting_on(self, collection: str, ids: set[int]) -> list[tuple[str, dict]]:
        raise NotImplementedError

    def _copy_problem(
        self, rec: dict, spec: dict, given: object, kept: object, copies: Copies
    ) -> tuple[str | None, Copy | None]:
        raise NotImplementedError

    def _keep(self, copy: Copy, copies: Copies) -> str | None:
        raise NotImplementedError

    def _sweep(self) -> int:
        raise NotImplementedError

    def change(
        self,
        collection: str,
        agent: str,
        may_change: Callable[[dict], bool],
        reason: str,
        ids: list | None = None,
        where: dict | None = None,
        new_values: dict | None = None,
        copies: Copies | None = None,
    ) -> ChangeResult:
        """Update (`new_values` given) or delete the records picked by `ids` or by `where`.

        `where` maps a field to the value it must have; all must match. `may_change` says
        whether the caller may touch a record. Everything is checked first: if any picked
        record may not be changed, any updated record would fail a gate, or the records of
        one key would no longer agree or come from different sources, nothing changes.
        `copies`: where a new copy (`copy` in `new_values`) is taken from (copies.py).
        """
        spec = self.schema[collection]
        res = ChangeResult()
        action = "delete" if new_values is None else "update"
        known = (
            set(spec["fields"])
            | set(UNIVERSAL)
            | (set(DERIVATION) if spec.get("derived") else set())
        )
        if where is not None:
            if unknown := sorted(set(where) - known - set(STAMPS)):
                res.problems.append(
                    f"`where` names fields the collection doesn't have: {', '.join(unknown)}"
                )
        if new_values is not None:
            if unknown := sorted(
                set(new_values) - known - {"copy"}
            ):  # `copy` is given, never stored
                res.problems.append(
                    f"`set` names fields the collection doesn't declare: {', '.join(unknown)}"
                )
        if res.problems:
            return res
        wanted = set(ids) if ids is not None else None
        target = {k: norm(v) for k, v in (where or {}).items()}

        def picked(rec: dict) -> bool:
            if wanted is not None:
                return rec.get("_id") in wanted
            return all(norm(rec.get(k)) == v for k, v in target.items())

        today = dt.datetime.now(dt.UTC).date()
        stamp = now()
        with self.lock:
            hits = [rec for rec in self._records(collection) if picked(rec)]
            if not hits:
                res.problems.append("no stored record matches")
                return res
            if wanted is not None and (missing := sorted(wanted - {r["_id"] for r in hits})):
                res.problems.append(
                    f"there is no record with `_id` {', '.join(map(str, missing[:10]))}"
                )
            others = Counter(str(r.get("_task") or r.get("_by")) for r in hits if not may_change(r))
            if others:
                res.problems.append(
                    f"{sum(others.values())} of the {len(hits)} matching records were written under other tasks "
                    f"({', '.join(sorted(others))}). You can change records you wrote and records written by tasks "
                    "you own; `lead` can change any. Ask with `send_message`."
                )
            new: dict[int, dict] = {}
            taken: dict[str, Copy] = {}  # new copies, kept once everything else passed
            recopied = False  # whether a record's `_copy` changes
            if new_values is not None and not res.problems:
                for r in hits:
                    body = {k: v for k, v in r.items() if k not in STAMPS} | new_values
                    body = {k: v for k, v in body.items() if v is not None}
                    given, copy = body.pop("copy", None), None
                    problem = record_problem(body, spec, today, self.data, self.ids)
                    if not problem and copies:
                        problem, copy = self._copy_problem(
                            body, spec, given, r.get("_copy"), copies
                        )
                    if problem:
                        res.problems.append(f"record {r['_id']}: {problem}")
                        continue
                    stamps = {s: r[s] for s in STAMPS if s in r}
                    if copy and given is not None:
                        # kept even when it is the record's own: that restores a copy gone missing
                        taken[copy.name] = copy
                        recopied |= copy.name != r.get("_copy")
                        stamps["_copy"] = copy.name
                    new[r["_id"]] = body | stamps | {"_edited_by": agent, "_edited_at": stamp}
                if not res.problems:
                    after = (new.get(r["_id"], r) for r in self._records(collection))
                    res.problems += disagreements(spec, after, set(new))
            for copy in taken.values() if not res.problems else ():
                assert copies is not None  # a copy is only taken with them
                if problem := self._keep(copy, copies):
                    res.problems.append(problem)
                    self._sweep()  # what this change kept before it ran out of room
                    break
            if res.problems:
                return res
            gone = {r["_id"] for r in hits}
            self._rewrite(
                collection,
                (
                    new[r["_id"]] if r.get("_id") in new else r
                    for r in self._records(collection)
                    if action == "update" or r.get("_id") not in gone
                ),
            )
            with (self.root / "changes.jsonl").open("a") as log:
                entry = {
                    "at": stamp,
                    "by": agent,
                    "collection": collection,
                    "action": action,
                    "ids": sorted(gone),
                    "reason": reason,
                }
                if new_values is not None:
                    # the fields stored: `copy` is given, and stored as `_copy` when a record's changed
                    entry["fields"] = sorted(
                        (set(new_values) - {"copy"}) | ({"_copy"} if recopied else set())
                    )
                # A derived record changed in this same change is its own, not resting on it.
                res.rested_on = [
                    (name, r)
                    for name, r in self._resting_on(collection, gone)
                    if not (name == collection and r.get("_id") in gone)
                ]
                res.yours = [(name, r) for name, r in res.rested_on if may_change(r)]
                if res.rested_on:
                    entry["rested_on"] = {
                        name: [r.get("_id") for n, r in res.rested_on if n == name]
                        for name in dict.fromkeys(n for n, _ in res.rested_on)
                    }
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.changes += 1
            res.copies_gone = self._sweep()
            self._load(collection)
            res.changed = len(hits)
            flags = self.personal[collection]
            res.flagged = [(i, flags[i][1]) for i in sorted(new) if i in flags]
        return res
