"""What a stored record is beside its fields, and which records hold the same value.

The orchestrator stamps every stored record (`STAMPS`): its number (`_id`), who wrote
it (`_by`, `_task`) and when (`_at`), and who last changed it (`_edited_by`,
`_edited_at`). A record's key is the values of its collection's `key` fields, compared
forgiving about case and spacing (`norm`); its digest is the values of every field the
collection declares, so two records with the same digest say the same thing.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json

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
