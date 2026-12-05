"""What a derived record was computed from.

A collection declared `derived` holds records computed from other records rather than
read at a source: an estimate, a total, a ranking. Such a record is the most likely to be
wrong, so it carries what it rests on (`DERIVATION`): its `inputs`, the stored records it
was computed from (by collection and `_id`) and the rows of a table in the run's --data
folder (the table, as a record read there names it, `data:<path>`, and what selects the
rows); its `method`, in a sentence; and its `assumptions`. The write gate
(schema.record_problem) refuses a derived record without them, or whose inputs are not
there (`inputs_problem`).

An input deleted or changed later leaves the records derived from it as they are: the
store does not delete on its own. The change says which derived records rested on it
(`StoreDerivations._resting_on`, logged in changes.jsonl), whoever owns the task that
wrote each is told (store_tools.py), and a task's reviewer is shown each derived record of
the task beside its inputs as they stand now (`derived_of`, `listed_derived`).

A derived record stored before task-swarm asked for its inputs (December 2026) has none
of the three fields. It reads as before and can be deleted; a correction of it must give
all three, like any record that lacks a field the gate now asks for.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping

from .observations import described

DATA = "data:"  # how a table in the run's --data folder is named, as in a record's `source`
DERIVATION: dict[str, dict] = {
    "inputs": {
        "type": "inputs",
        "required": True,
        "about": 'what it was computed from, a list: `{"collection": <name>, "ids": [<_id>, ...]}` for stored '
        'records, and, in a run given a folder of data, `{"table": "data:<path>", "rows": <the key, or the '
        "filter in words>}` for rows of a table in /task/data",
    },
    "method": {
        "type": "string",
        "required": True,
        "max_length": 500,
        "about": "how it was computed from its inputs, in a sentence",
    },
    "assumptions": {
        "type": "strings",
        "required": True,
        "about": "what it rests on that its inputs don't show, a list of sentences",
    },
}
SHAPE = (
    'must be a list of what the record was computed from, each `{"collection": <name>, "ids": [<_id>, ...]}` '
    'or `{"table": "data:<path>", "rows": <the key, or the filter in words>}`'
)


def inputs_problem(
    value: object, stored: Mapping[str, set[int]], table_problem: Callable[[str], str | None]
) -> str | None:
    """What is wrong with a derived record's `inputs`, or None. `stored` maps a collection
    to the `_id`s it holds; `table_problem` says what is wrong with a table's path."""
    if not isinstance(value, list) or not value:
        return SHAPE
    for item in value:
        if not isinstance(item, dict) or set(item) not in (
            {"collection", "ids"},
            {"table", "rows"},
        ):
            return SHAPE
        if "table" in item:
            table, rows = item["table"], item["rows"]
            if not isinstance(table, str) or not table.startswith(DATA):
                return f"names a table as `data:<path>`, its path under /task/data, not {json.dumps(table)}"
            if not isinstance(rows, str) or not rows.strip():
                return (
                    f"names `{table}` without its `rows`: the table's key, or the filter in words"
                )
            if problem := table_problem(table[len(DATA) :]):
                return problem
            continue
        name, ids = item["collection"], item["ids"]
        if not isinstance(ids, list) or not ids or any(type(i) is not int for i in ids):
            return (
                f"names collection `{name}` without its `ids`: a list of the `_id`s of its records"
            )
        if not isinstance(name, str) or name not in stored:
            return f"names collection `{name}`, which the store doesn't have"
        if missing := sorted(set(ids) - stored[name]):
            return (
                f"names `{name}` records {', '.join(map(str, missing[:10]))}, which are not in the store: give "
                "the `_id` of each stored record it was computed from"
            )
    return None


def strings_problem(value: object) -> str | None:
    """What is wrong with a list of sentences, such as `assumptions`, or None."""
    if not isinstance(value, list) or not value:
        return "must be a list of sentences, at least one"
    if any(not isinstance(s, str) or not s.strip() or len(s) > 500 for s in value):
        return "must be a list of sentences, each a non-empty string of at most 500 characters"
    return None


def cites(rec: dict, collection: str, ids: set[int]) -> bool:
    """Whether a derived record names one of these records of `collection` among its inputs."""
    inputs = rec.get("inputs")
    return isinstance(inputs, list) and any(
        isinstance(i, dict) and i.get("collection") == collection and ids & set(i.get("ids") or ())
        for i in inputs
    )


class StoreDerivations:
    """The part of Store that follows derived records to their inputs. It uses the Store's
    `schema`, `lock` and `_records`."""

    lock: threading.Lock
    schema: dict

    def _records(self, name: str) -> Iterator[dict]:
        raise NotImplementedError

    def _resting_on(self, collection: str, ids: set[int]) -> list[tuple[str, dict]]:
        """The derived records, in any collection, that name one of these records among their
        inputs. Called with the lock held."""
        out = []
        for name, spec in self.schema.items():
            if spec.get("derived"):
                out += [(name, r) for r in self._records(name) if cites(r, collection, ids)]
        return out

    def derived_of(self, task: str) -> list[tuple[str, dict, str, list[str]]]:
        """The derived records of `task` or of its sub-tasks: for each, the collection, the
        record, its values, and a line for each of its inputs as it stands now."""

        def ours(rec: dict) -> bool:
            by = str(rec.get("_task") or "")
            return by == task or by.startswith(task + ".")

        with self.lock:
            found = [
                (name, rec)
                for name, spec in self.schema.items()
                if spec.get("derived")
                for rec in self._records(name)
                if ours(rec)
            ]
            wanted: dict[str, set[int]] = {}
            for _, rec in found:
                for item in _items(rec):
                    if isinstance(item.get("ids"), list) and item.get("collection") in self.schema:
                        wanted.setdefault(item["collection"], set()).update(
                            i for i in item["ids"] if type(i) is int
                        )
            have = {
                (name, r.get("_id")): r
                for name, ids in wanted.items()
                for r in self._records(name)
                if r.get("_id") in ids
            }
            fields = {name: set(spec["fields"]) for name, spec in self.schema.items()}
        return [
            (name, rec, _values(rec, fields[name]), _inputs_shown(rec, have, fields))
            for name, rec in found
        ]


def _items(rec: dict) -> list[dict]:
    inputs = rec.get("inputs")
    return [i for i in inputs if isinstance(i, dict)] if isinstance(inputs, list) else []


MAX_INPUTS_SHOWN = 10


def _inputs_shown(
    rec: dict, have: dict[tuple[str, object], dict], fields: dict[str, set[str]]
) -> list[str]:
    """A line per input of a derived record: the input as it stands now, or that it changed
    after the record was written, or that it is gone."""
    written = rec.get("_edited_at") or rec.get("_at") or ""
    lines = []
    for item in _items(rec):
        if "table" in item:
            lines.append(f"table `{item.get('table')}`, rows: {item.get('rows')}")
            continue
        name = item.get("collection")
        for i in item.get("ids") or ():
            got = have.get((name, i))
            if got is None:
                lines.append(f"`{name}` record {i}: no longer in the store")
                continue
            values = _values(got, fields.get(str(name), set()))[:200]
            changed = (got.get("_edited_at") or "") > written
            lines.append(
                f"`{name}` {described(got)}: {values}"
                + (", changed after the derived record was written" if changed else "")
            )
    if len(lines) > MAX_INPUTS_SHOWN:
        return lines[:MAX_INPUTS_SHOWN] + [f"and {len(lines) - MAX_INPUTS_SHOWN} more inputs"]
    return lines


def _values(rec: dict, fields: set[str]) -> str:
    """The values of the fields a record's collection declares, as JSON."""
    return json.dumps({k: rec[k] for k in rec if k in fields}, ensure_ascii=False)


MAX_DERIVED_LISTED = 20


def listed_derived(found: Iterable[tuple[str, dict, str, list[str]]]) -> str:
    """Derived records with their method, assumptions and inputs (`derived_of`), at most
    MAX_DERIVED_LISTED of them."""
    found = list(found)
    out = []
    for name, rec, values, inputs in found[:MAX_DERIVED_LISTED]:
        head = f"- `{name}` record {rec.get('_id')}: {values[:300]}"
        if not any(f in rec for f in DERIVATION):
            out.append(
                f"{head}\n  It names no inputs: it was stored before task-swarm asked for them."
            )
            continue
        assumptions = rec.get("assumptions")
        assumptions = assumptions if isinstance(assumptions, list) else []
        out.append(
            f"{head}\n  Method: {rec.get('method')}\n  Assumptions: "
            + " ".join(map(str, assumptions))
            + "\n  Inputs:\n"
            + "\n".join(f"  - {line}" for line in inputs)
        )
    if len(found) > MAX_DERIVED_LISTED:
        out.append(f"- and {len(found) - MAX_DERIVED_LISTED} more derived records, in /task/store")
    return "\n".join(out)
