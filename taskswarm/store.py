"""The store: what the team has found, in a structure decided before the work starts.

The lead declares collections and their fields in the plan. Every write goes through
the same gates (schema.py), so nothing lands in the store "make it up as we go". A
gate refuses the record and says why. A signal lets it through and is kept for
the lead and the reviewers: two records with the same key and different values are
a conflict, the first is kept, and both are written to signals.jsonl.

A stored record can be corrected or removed (`change`, in corrections.py), by whoever
the caller says may.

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

from .corrections import MAX_REASONS, StoreCorrections
from .observations import STAMPS, digest, key, now
from .schema import StoreSchema, record_problem


@dataclass
class WriteResult:
    accepted: int = 0
    duplicates: int = 0
    conflicts: int = 0
    rejected: int = 0
    reasons: Counter = field(default_factory=Counter)
    examples: list[str] = field(default_factory=list)

    def text(self, collection: str) -> str:
        lines = [
            f"{collection}: {self.accepted} accepted, {self.rejected} rejected, "
            f"{self.duplicates} already there, {self.conflicts} in conflict with an existing record."
        ]
        if self.conflicts:
            lines.append(
                "A conflict is a record with the same key as a stored one and different values. The stored "
                "one was kept and both were logged in /task/store/signals.jsonl. If the stored one is the "
                "wrong one, correct it with `store_update`; otherwise say so in your report."
            )
        if self.rejected:
            lines.append("Rejected (nothing was written for these):")
            lines += [f"- {n} x {reason}" for reason, n in self.reasons.most_common(MAX_REASONS)]
            lines += [f"  e.g. {e}" for e in self.examples[:3]]
        return "\n".join(lines)


class Store(StoreSchema, StoreCorrections):
    def __init__(self, root: Path, data: Path | None = None) -> None:
        self.root, self.data = root, data  # data: the run's --data folder, for `data:` sources
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.schema: dict = {}
        path = root / "schema.json"
        if path.exists():
            self.schema = json.loads(path.read_text())
        # collection -> key tuple -> digest of the declared fields
        self.keys: dict[str, dict[tuple, str]] = {}
        self.counts: Counter = Counter()
        self.last_id: Counter = Counter()  # collection -> the highest `_id` given so far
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
        unnumbered = False
        for rec in self._records(name):
            self.counts[name] += 1
            if "_id" in rec:
                self.last_id[name] = max(self.last_id[name], rec["_id"])
            else:
                unnumbered = True
            if (k := key(self.schema[name], rec)) is not None:
                self.keys[name][k] = digest(self.schema[name], rec)
        if unnumbered:  # a store written before records were numbered

            def numbered() -> Iterator[dict]:
                for rec in self._records(name):
                    if "_id" not in rec:
                        self.last_id[name] += 1
                        rec = {**rec, "_id": self.last_id[name]}
                    yield rec

            self._rewrite(name, list(numbered()))

    # --- writes ----------------------------------------------------------------------

    def write(
        self, collection: str, records: Iterable[object], agent: str, task: str | None
    ) -> WriteResult:
        """Append the records that pass the gates. Raises KeyError for an unknown collection."""
        spec = self.schema[collection]
        res = WriteResult()
        today = dt.datetime.now(dt.UTC).date()
        stamp = now()
        with (
            self.lock,
            self._path(collection).open("a") as out,
            (self.root / "signals.jsonl").open("a") as sig,
        ):
            for rec in records:
                if isinstance(rec, dict):
                    rec = {k: v for k, v in rec.items() if k not in STAMPS}
                if problem := record_problem(rec, spec, today, self.data):
                    res.rejected += 1
                    res.reasons[problem] += 1
                    if len(res.examples) < 3:
                        res.examples.append(json.dumps(rec, ensure_ascii=False)[:300])
                    continue
                assert isinstance(rec, dict)  # record_problem refuses anything else
                k = key(spec, rec)
                d = digest(spec, rec)
                stamped = rec | {
                    "_id": self.last_id[collection] + 1,
                    "_by": agent,
                    "_task": task,
                    "_at": stamp,
                }
                if k is not None and k in self.keys[collection]:
                    if self.keys[collection][k] == d:
                        res.duplicates += 1
                    else:
                        res.conflicts += 1
                        self.signals += 1
                        sig.write(
                            json.dumps(
                                {
                                    "kind": "conflict",
                                    "collection": collection,
                                    "key": list(k),
                                    "not_stored": stamped,
                                },
                                ensure_ascii=False,
                            )
                            + "\n"
                        )
                    continue
                out.write(json.dumps(stamped, ensure_ascii=False) + "\n")
                self.last_id[collection] += 1
                if k is not None:
                    self.keys[collection][k] = d
                self.counts[collection] += 1
                res.accepted += 1
        return res
