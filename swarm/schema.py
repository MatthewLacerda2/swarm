"""The store's schema: what the lead may declare for a collection, and the gates a record
passes before it is stored:

  - the collection exists and the record has no field the schema doesn't declare;
  - required fields are present and every value has its declared type and range;
  - every record says where it came from and what that source is worth (UNIVERSAL):
    `source`, `retrieved`, `source_type`, `self_reported` and `as_of`. A collection
    declared `derived` (computed from other records, not read from a page) is exempt;
    its records say instead what they were computed from, and how (DERIVATION, in
    derivations.py), and every stored record they name must be in the store.

A record read from a table in the run's `--data` folder names it as `data:<path>`, the
table's path under that folder; the gate checks that the path is there
(`_table_problem`). The folder is the user's and read-only to agents, so nothing an agent
wrote can be there to be found.

`record_problem` is that gate, for a new record and for a corrected one alike. The
Store's own side of the schema (whether a plan's collections can be merged into it,
merging them into schema.json, describing them to agents) is StoreSchema, part of Store.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import threading
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

from .copies import COPY_AT
from .derivations import DATA, DERIVATION, inputs_problem, strings_problem
from .observations import Group, counted, value_problem

TYPES = ("string", "integer", "number", "boolean", "date", "url")
# Used with fullmatch: `$` also matches before a final newline, so "2021-06-30\n" would pass.
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,39}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
AS_OF_RE = re.compile(r"\d{4}(-\d{2}){0,2}")  # a day, a month or a year
SOURCE_TYPES = ("register", "filing", "own", "news", "aggregator", "forum", "other")
# Fields every record may carry, beside those its collection declares. `required` ones are
# required unless the collection is derived; `about` says what the field is for, in the
# refusal of a record without it and in the run folder's README. The types `source` and
# `as_of` are these fields' own: a collection can't declare them.
UNIVERSAL: dict[str, dict] = {
    "source": {
        "type": "source",
        "required": True,
        "about": "where the record was read: its http(s) URL, or, in a run given a folder of data, "
        "`data:<path>` for a table in /task/data",
    },
    "retrieved": {"type": "date", "required": True, "about": "the day it was read"},
    "source_type": {
        "type": "string",
        "enum": list(SOURCE_TYPES),
        "required": True,
        "about": f"what kind of source it is, one of {', '.join(SOURCE_TYPES)}",
    },
    "self_reported": {
        "type": "boolean",
        "required": True,
        "about": "true when the source is the record's subject speaking about itself",
    },
    "as_of": {
        "type": "as_of",
        "required": True,
        "about": "the date the information refers to, not the day it was read: YYYY-MM-DD, YYYY-MM or "
        "YYYY, as precise as the source is, or `unknown` when it gives none",
    },
    "quote": {
        "type": "string",
        "max_length": 500,
        "about": "the words on the page that support the record",
    },
    "copy_at": {  # its gate, and the copy it is checked against, are in copies.py
        "type": "string",
        "max_length": 500,
        "about": "where in the record's copy (`_copy`) the value is: " + COPY_AT,
    },
}


def schema_problems(collections: object, kept: dict | None = None) -> list[str]:
    """Everything wrong with a schema, in words the lead can act on. `kept` is the schema
    already stored: a collection in it that declared a field before the name was
    universal may keep declaring it, since a field of a collection with records can't
    be removed."""
    if not isinstance(collections, dict):
        return ["`collections` must be an object mapping a collection name to its definition"]
    out: list[str] = []
    for name, c in collections.items():
        where = f"collection `{name}`"
        if (
            not isinstance(name, str)
            or not NAME_RE.fullmatch(name)
            or name in ("signals", "schema")
        ):
            out.append(
                f"{where}: the name must be lowercase letters, digits and _ (start with a letter), "
                "and not `signals` or `schema`"
            )
        if not isinstance(c, dict):
            out.append(f"{where}: must be an object with `fields`")
            continue
        unknown = set(c) - {"description", "fields", "key", "value", "derived"}
        if unknown:
            out.append(
                f"{where}: unknown settings {sorted(unknown)}; allowed: description, fields, key, value, "
                "derived"
            )
        fields = c.get("fields")
        if not isinstance(fields, dict) or not fields:
            out.append(f"{where}: `fields` must list at least one field")
            continue
        declared = ((kept or {}).get(name) or {}).get("fields", {})
        for fname, spec in fields.items():
            fwhere = f"{where}, field `{fname}`"
            if not isinstance(fname, str) or not NAME_RE.fullmatch(fname):
                out.append(
                    f"{fwhere}: the name must be lowercase letters, digits and _ (start with a letter)"
                )
            elif fname in UNIVERSAL and fname not in declared:
                out.append(
                    f"{fwhere}: every record already has {', '.join(f'`{u}`' for u in UNIVERSAL)}; "
                    "don't declare them"
                )
            elif c.get("derived") and fname in DERIVATION and fname not in declared:
                out.append(
                    f"{fwhere}: every record of a derived collection already has "
                    f"{', '.join(f'`{u}`' for u in DERIVATION)}; don't declare them"
                )
            if not isinstance(spec, dict) or spec.get("type") not in TYPES:
                out.append(f"{fwhere}: needs a `type`, one of {', '.join(TYPES)}")
                continue
            unknown = set(spec) - {"type", "required", "enum", "min", "max", "description"}
            if unknown:
                out.append(
                    f"{fwhere}: unknown settings {sorted(unknown)}; allowed: type, required, enum, min, max, "
                    "description"
                )
            if "enum" in spec and (not isinstance(spec["enum"], list) or not spec["enum"]):
                out.append(f"{fwhere}: `enum` must be a non-empty list")
        key = c.get("key", [])
        if not isinstance(key, list) or any(not isinstance(k, str) or k not in fields for k in key):
            out.append(f"{where}: `key` must be a list of this collection's own fields")
        elif any(not fields[k].get("required") for k in key if isinstance(fields.get(k), dict)):
            out.append(f"{where}: every `key` field must be `required`")
        if problem := value_problem(c):
            out.append(f"{where}: {problem}")
    return out


def _value_problem(value: object, spec: dict) -> str | None:
    t = spec["type"]
    if t == "string":
        if not isinstance(value, str) or not value.strip():
            return "must be a non-empty string"
        if "max_length" in spec and len(value) > spec["max_length"]:
            return f"must be at most {spec['max_length']} characters"
    elif t == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return "must be an integer"
    elif t == "number":
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            return "must be a number"
    elif t == "boolean":
        if not isinstance(value, bool):
            return "must be true or false"
    elif t == "date":
        if not isinstance(value, str) or not DATE_RE.fullmatch(value):
            return "must be a date written YYYY-MM-DD"
        try:
            dt.date.fromisoformat(value)
        except ValueError:
            return "is not a real date"
    elif t == "url":
        if not _is_url(value):
            return "must be an http(s) URL"
    elif t == "source":
        if isinstance(value, str) and value.startswith(DATA):
            if _bad_path(value[len(DATA) :]):
                return (
                    "must name a table by its path under /task/data, as `data:<folder>/<file>`: no leading "
                    "/task/data or /, no `..`"
                )
        elif not _is_url(value):
            return (
                "must be the http(s) URL the record was read from, or, in a run given a folder of data, "
                "`data:<path>` for a table in /task/data"
            )
    elif t == "strings":
        return strings_problem(value)
    elif t == "as_of":
        if value == "unknown":
            return None
        if not isinstance(value, str) or not AS_OF_RE.fullmatch(value):
            return "must be the date the information refers to, YYYY-MM-DD, YYYY-MM or YYYY, or `unknown`"
        try:
            dt.date.fromisoformat((value + "-01-01")[:10])
        except ValueError:
            return "is not a real date"
    if "enum" in spec and value not in spec["enum"]:
        return f"must be one of {spec['enum']}"
    if t in ("integer", "number"):
        if "min" in spec and value < spec["min"]:
            return f"must be at least {spec['min']}"
        if "max" in spec and value > spec["max"]:
            return f"must be at most {spec['max']}"
    return None


def _bad_path(path: str) -> bool:
    """Whether a table's path under /task/data is not written as one: `a/b`, no `..`."""
    return any(p.strip() != p or p in ("", ".", "..") or "\0" in p for p in path.split("/"))


def _is_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    u = urlparse(value)
    return u.scheme in ("http", "https") and bool(u.netloc) and " " not in value


def record_problem(
    record: object,
    collection: dict,
    today: dt.date,
    data: Path | None = None,
    stored: Mapping[str, set[int]] | None = None,
) -> str | None:
    """The first gate this record fails, or None. `data` is the run's --data folder;
    `stored` maps each collection to the `_id`s it holds, which a derived record's inputs
    must be among."""
    if not isinstance(record, dict):
        return "a record must be a JSON object"
    fields = collection["fields"]
    derived = bool(collection.get("derived"))
    for name in record:
        if name not in fields and name not in UNIVERSAL and not (derived and name in DERIVATION):
            if name in DERIVATION:
                return f"unknown field `{name}`: only a record of a derived collection names its `{name}`"
            return f"unknown field `{name}`: the schema doesn't declare it"
    for name, spec in fields.items():
        value = record.get(name)
        if value is None:
            if spec.get("required"):
                return f"`{name}` is required"
            continue
        if problem := _value_problem(value, spec):
            return f"`{name}` {problem}"
    # A collection declared before a name was universal keeps its own: checked as declared.
    universal = {n: spec for n, spec in UNIVERSAL.items() if n not in fields}
    derivation = {n: spec for n, spec in DERIVATION.items() if n not in fields} if derived else {}
    missing = [
        f"`{n}` is required: {spec['about']}"
        for n, spec in (derivation if derived else universal).items()
        if spec.get("required") and record.get(n) is None
    ]
    if missing:  # all at once: a record from before a field existed may lack several
        return "; ".join(missing)
    for name, spec in (universal | derivation).items():
        value = record.get(name)
        if value is None:
            continue
        if spec["type"] == "inputs":
            problem = inputs_problem(
                value, stored or {}, lambda path: _path_problem("inputs", path, data)
            )
        else:
            problem = _value_problem(value, spec)
        if problem:
            return f"`{name}` {problem}"
    if record.get("retrieved") and dt.date.fromisoformat(
        record["retrieved"]
    ) > today + dt.timedelta(days=1):
        return "`retrieved` is in the future"
    return _table_problem(record, data)


def _table_problem(record: dict, data: Path | None) -> str | None:
    """What is wrong with a record read from a table in the --data folder, or None."""
    source = record.get("source")
    if not (isinstance(source, str) and source.startswith(DATA)):
        return None
    if problem := _path_problem("source", source[len(DATA) :], data):
        return f"`source` {problem}"
    if record.get("source_type", "register") != "register":
        return "`source_type` must be `register` for a record read from a table in /task/data"
    return None


def _path_problem(field: str, path: str, data: Path | None) -> str | None:
    """What is wrong with `path` as a table in the --data folder, named in `field`, or None."""
    if _bad_path(path):
        return "must name a table by its path under /task/data, as `data:<folder>/<file>`: no `..`"
    if data is None:
        return f"names `{path}` in /task/data, but this run was given no folder of data: " + (
            "give the URL the record was read from"
            if field == "source"
            else "name stored records instead"
        )
    # Resolved, so a symlink in the user's folder that leads out of it tells nothing about
    # the host: inside the sandbox it leads nowhere either.
    try:
        target = (data / path).resolve()
    except ValueError, OSError:  # a name the file system can't hold, such as a lone surrogate
        target = None
    if not (target and target.is_relative_to(data.resolve()) and target.exists()):
        return f"names `{path}`, which is not in /task/data: give the table's path under /task/data"
    return None


def _named(c: dict) -> frozenset[str] | None:
    """A collection's `value` as two of them are compared: its fields in any order, or None
    where it names none (every declared field, which is not the same as `[]`)."""
    return None if c.get("value") is None else frozenset(c["value"])


class StoreSchema:
    """The part of Store that holds its schema: whether a plan's collections can be merged
    into it, merging them into schema.json, and describing them to agents. It uses the
    Store's `root`, `lock`, `schema`, `keys`, `ids`, `counts` and `_path`."""

    root: Path
    lock: threading.Lock
    schema: dict
    keys: dict[str, dict[tuple, Group]]
    ids: dict[str, set[int]]
    counts: Counter

    def _path(self, collection: str) -> Path:
        """Where a collection's records are kept: the Store says."""
        raise NotImplementedError

    def merge_problems(self, collections: dict) -> list[str]:
        """What stops `collections` from being merged into the current schema."""
        out = schema_problems(collections, self.schema)
        if out:
            return out
        for name, new in collections.items():
            old = self.schema.get(name)
            if not old or not self.counts[name]:
                continue
            where = f"collection `{name}` already holds {self.counts[name]} records, so"
            if (
                (old.get("key") or []) != (new.get("key") or [])
                or bool(old.get("derived")) != bool(new.get("derived"))
                or _named(old) != _named(new)
            ):
                out.append(
                    f"{where} its `key`, `value` and `derived` can't change; make a new collection instead"
                )
            for fname, spec in old["fields"].items():
                if fname not in new["fields"]:
                    out.append(f"{where} field `{fname}` can't be removed")
                elif new["fields"][fname].get("type") != spec["type"]:
                    out.append(f"{where} field `{fname}` can't change type")
            for fname, spec in new["fields"].items():
                if fname not in old["fields"] and spec.get("required"):
                    out.append(f"{where} the new field `{fname}` can't be required")
        return out

    def merge(self, collections: dict) -> None:
        with self.lock:
            for name, c in collections.items():
                self.schema[name] = c
                self.keys.setdefault(name, {})
                self.ids.setdefault(name, set())
                self._path(name).touch()
            tmp = self.root / "schema.json.tmp"
            tmp.write_text(json.dumps(self.schema, indent=1, ensure_ascii=False))
            os.replace(tmp, self.root / "schema.json")

    def describe(self) -> str:
        if not self.schema:
            return "The store has no collections."
        lines = []
        for name, c in self.schema.items():
            head = f"- `{name}` ({counted(self.counts[name], self.keys.get(name))})"
            if c.get("derived"):
                head += ", derived"
            if c.get("key"):
                head += f", key: {', '.join(c['key'])}"
            if c.get("value") is not None:
                head += f", value: {', '.join(c['value']) or 'the key alone'}"
            if c.get("description"):
                head += f": {c['description']}"
            lines.append(head)
            for fname, spec in c["fields"].items():
                bits = [spec["type"]]
                if spec.get("required"):
                    bits.append("required")
                if "enum" in spec:
                    bits.append("one of " + ", ".join(map(str, spec["enum"])))
                if "min" in spec:
                    bits.append(f"min {spec['min']}")
                if "max" in spec:
                    bits.append(f"max {spec['max']}")
                desc = f": {spec['description']}" if spec.get("description") else ""
                lines.append(f"  - `{fname}` ({', '.join(bits)}){desc}")
        return "\n".join(lines)
