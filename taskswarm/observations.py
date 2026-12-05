"""What a stored record is beside its fields, and which records hold the same value.

The orchestrator stamps every stored record (`STAMPS`): its number (`_id`), who wrote
it (`_by`, `_task`) and when (`_at`), and who last changed it (`_edited_by`,
`_edited_at`). A record's key is the values of its collection's `key` fields, compared
forgiving about case and spacing (`norm`); its digest is the values of every field the
collection declares, so two records with the same digest say the same thing.

A stored record is one observation: a value as one source gave it. The records of one
key are a `Group`: they agree on every declared field, and each was read at a different
source. A second source giving the same value is stored as a record of its own, so
whoever reads the key sees every source behind it; the same source read again is the
same observation, and keeps the later `retrieved`. Whether the sources of a group are
independent is the reviewer's to judge, not a gate's. (Different values for one key are
a conflict, kept out of the store: store.py.)
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

STAMPS = ("_id", "_by", "_task", "_at", "_edited_by", "_edited_at")


def now() -> str:
    """The time a stamp carries."""
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def norm(value: object) -> object:
    return " ".join(value.split()).casefold() if isinstance(value, str) else value


def key(spec: dict, rec: dict) -> tuple | None:
    """The record's key in its collection, or None for a collection without one."""
    fields = spec.get("key") or []
    return tuple(norm(rec.get(k)) for k in fields) if fields else None


def digest(spec: dict, rec: dict) -> str:
    """A hash of the values of the fields the collection declares."""
    body = {k: norm(rec.get(k)) for k in sorted(spec["fields"]) if rec.get(k) is not None}
    return hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def source(rec: dict) -> object:
    """The source a record was read at, as sources are compared: None in a derived collection."""
    return norm(rec.get("source"))


@dataclass
class Group:
    """The stored records of one key: the digest they share, and for each source the
    `_id` and `retrieved` of the record read there."""

    digest: str
    sources: dict[object, tuple[int, str | None]] = field(default_factory=dict)

    def add(self, rec: dict) -> None:
        self.sources.setdefault(source(rec), (rec["_id"], rec.get("retrieved")))


def disagreements(spec: dict, records: Iterable[dict], changed: set[int]) -> list[str]:
    """What breaks a group in `records`, a collection as a change would leave it: each
    changed record whose key is also held by a record with other values, or by another
    record from the same source."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for rec in records:
        if (k := key(spec, rec)) is not None:
            groups[k].append(rec)
    out = []
    for k, recs in groups.items():
        for rec in (r for r in recs if r["_id"] in changed):
            others = [o for o in recs if o is not rec]
            differ = [o["_id"] for o in others if digest(spec, o) != digest(spec, rec)]
            same = [o["_id"] for o in others if source(o) == source(rec)]
            held = f"the key {', '.join(map(str, k))}"
            if differ:
                out.append(
                    f"record {rec['_id']}: {_have(differ)} {held} with other values. The records of one key are one value read at "
                    "different sources, so they must agree: change them together, or delete the wrong one"
                )
            elif same:
                out.append(f"record {rec['_id']}: {_have(same)} {held} from the same source")
    return out


def _have(ids: list[int]) -> str:
    """`record 2 has`, `records 2, 3 have`."""
    shown = ", ".join(map(str, ids[:10]))
    return f"record {shown} has" if len(ids) == 1 else f"records {shown} have"


def described(rec: dict) -> str:
    """A record of a group as a reviewer is shown it: where it was read and what that source is."""
    kind = rec.get("source_type") or "no `source_type`"
    reported = {True: "self-reported", False: "not self-reported"}.get(
        rec.get("self_reported"), "no `self_reported`"
    )
    as_of = f"as of {rec['as_of']}" if rec.get("as_of") else "no `as_of`"
    return f"record {rec.get('_id')}, task `{rec.get('_task')}`: {rec.get('source')} ({kind}, {reported}, {as_of})"


MAX_KEYS_LISTED = 20


def listed(found: list[tuple[str, tuple, list[dict]]]) -> str:
    """Keys with their records (`Store.agreeing`), one line per record, at most MAX_KEYS_LISTED keys."""
    lines = [
        f"- `{name}`, key {', '.join(map(str, k))}:\n"
        + "\n".join(f"  - {described(r)}" for r in recs)
        for name, k, recs in found[:MAX_KEYS_LISTED]
    ]
    if len(found) > MAX_KEYS_LISTED:
        lines.append(f"- and {len(found) - MAX_KEYS_LISTED} more keys, in /task/store")
    return "\n".join(lines)
