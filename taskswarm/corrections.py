"""Correcting the store: a stored record updated or deleted, by whoever the caller says may.

The result has to pass the same gates as a new record (schema.py), the whole change is
applied or none of it, and what was done to which records, by whom and why goes in
changes.jsonl. The old content is not kept there, so a record removed for holding
something it should not hold is really gone.

`StoreCorrections` is the part of Store that does it: it uses the Store's `schema`,
`lock`, `keys`, `data`, `root`, `changes`, `_records`, `_rewrite` and `_load`.
"""

from __future__ import annotations

import datetime as dt
import json
import threading
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .observations import STAMPS, key, norm, now
from .schema import UNIVERSAL, record_problem

MAX_REASONS = 10


@dataclass
class ChangeResult:
    changed: int = 0
    problems: list[str] = field(default_factory=list)  # why nothing was changed

    def text(self, collection: str, action: str) -> str:
        if self.problems:
            return "Nothing was changed:\n" + "\n".join(
                f"- {p}" for p in self.problems[: MAX_REASONS + 2]
            )
        done = "deleted" if action == "delete" else "updated"
        return f"{collection}: {self.changed} records {done}. Logged in /task/store/changes.jsonl."


class StoreCorrections:
    root: Path
    data: Path | None
    lock: threading.Lock
    schema: dict
    keys: dict[str, dict[tuple, str]]
    changes: int

    def _records(self, name: str) -> Iterator[dict]:
        raise NotImplementedError

    def _rewrite(self, name: str, records: Iterable[dict]) -> None:
        raise NotImplementedError

    def _load(self, name: str) -> None:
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
    ) -> ChangeResult:
        """Update (`new_values` given) or delete the records picked by `ids` or by `where`.

        `where` maps a field to the value it must have; all must match. `may_change` says
        whether the caller may touch a record. Everything is checked first: if any picked
        record may not be changed, or any updated record would fail a gate, nothing changes.
        """
        spec = self.schema[collection]
        res = ChangeResult()
        action = "delete" if new_values is None else "update"
        known = set(spec["fields"]) | set(UNIVERSAL)
        if where is not None:
            if unknown := sorted(set(where) - known - set(STAMPS)):
                res.problems.append(
                    f"`where` names fields the collection doesn't have: {', '.join(unknown)}"
                )
        if new_values is not None:
            if unknown := sorted(set(new_values) - known):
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
            if new_values is not None and not res.problems:
                # keys held by the records that stay as they are
                taken = dict(self.keys[collection])
                for r in hits:
                    taken.pop(key(spec, r), None)
                seen: dict[tuple, int] = {}
                for r in hits:
                    body = {k: v for k, v in r.items() if k not in STAMPS} | new_values
                    body = {k: v for k, v in body.items() if v is not None}
                    if problem := record_problem(body, spec, today, self.data):
                        res.problems.append(f"record {r['_id']}: {problem}")
                        continue
                    k = key(spec, body)
                    if k is not None and (k in taken or k in seen):
                        res.problems.append(
                            f"record {r['_id']}: another record already has the key "
                            f"{', '.join(map(str, k))}"
                        )
                        continue
                    if k is not None:
                        seen[k] = r["_id"]
                    stamps = {s: r[s] for s in STAMPS if s in r}
                    new[r["_id"]] = body | stamps | {"_edited_by": agent, "_edited_at": stamp}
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
                    entry["fields"] = sorted(new_values)
                log.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self.changes += 1
            self._load(collection)
            res.changed = len(hits)
        return res
