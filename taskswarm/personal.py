"""What the store recognises as personal data in a record, and who is told about it.

Agents collect records from the web, and a page can show somebody's CPF, e-mail address
or phone number beside what the task is after. When a record is written or changed, the
store looks in every field for what a pattern can recognise (`KINDS`): a CPF whose check
digits are right, an e-mail address, a Brazilian phone number written as one. A person's
name is not something a pattern can recognise, and is left alone.

The store flags and never refuses, and nothing switches the check off (the user's
decision): the record is stored, and the agent is asked to keep it only if its task needs
it. When that is not clear, it is kept. What was kept is shown to the task's reviewer and
counted in the run's README. A flag names the record, the field and the kind of thing
recognised, never the value, so nothing recognised is copied into a log, an event or a
message.

Nothing is stored about a flag: it follows from the record, so the store finds it again
when it loads, a store from before this check included. `StorePersonal` is the part of
Store that keeps the flags of the records stored now; it uses the Store's `lock` and
`schema`.
"""

from __future__ import annotations

import re
import threading
from collections import Counter

from .observations import STAMPS

KINDS = {"cpf": "a CPF", "email": "an e-mail address", "phone": "a Brazilian phone number"}

# 123.456.789-09, or the same digits without the dots and the dash, not inside a longer
# number (a CNPJ, a sum with thousands separators). Any other 11-digit number passes the
# check digits about 1 time in 100, a FISTEL number among them, and is flagged as a CPF.
# A bare CPF with only a comma before the next number (`52998224725,12`) is missed: that
# is how a sum is written.
CPF_RE = re.compile(r"(?<!\d)(?<!\d[.,/-])\d{3}\.?\d{3}\.?\d{3}-?\d{2}(?![.,/-]?\d)")
# Not an image's name for a denser screen (`logo@2x.png`).
EMAIL_RE = re.compile(
    r"(?<![\w.%+-])[\w.%+-]+@(?!\d+(?:\.\d+)?x\.)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"
)
# An area code (11 to 99) and a landline's 8 digits or a mobile's 9, with +55 or not.
# Only written as a phone number: digits alone are a CPF, a code or a count as often.
# Figures written the same way (`12 3456 7890` in a table) match too: telling them apart
# would lose `11 3456 7890` and `11 3456.7890`, which is how pages write phone numbers.
PHONE_RE = re.compile(
    r"(?<![\w+])(?:\+\s?55[\s.-]?)?(?:\(\s?[1-9]{2}\s?\)|[1-9]{2})[\s-]?"
    r"(?:9\s?\d{4}|[2-9]\d{3})[\s.-]?\d{4}(?!\d)"
)


def _cpf(digits: str) -> bool:
    """Whether 11 digits are a CPF: the last two are its check digits, and not all the same."""
    if len(set(digits)) == 1:
        return False
    d = [int(c) for c in digits]
    for n in (9, 10):
        if sum(x * w for x, w in zip(d, range(n + 1, 1, -1), strict=False)) * 10 % 11 % 10 != d[n]:
            return False
    return True


# What each of them needs, quick to look for: an `@`, or eleven characters or more of
# digits and the signs a CPF or a phone number is written with (a date has ten).
_MAYBE = re.compile(r"@|\d[\d\s.()+-]{9,}\d")


def kinds(text: str) -> set[str]:
    """The kinds of personal data recognised in `text`."""
    found: set[str] = set()
    if not _MAYBE.search(text):
        return found
    if "@" in text and EMAIL_RE.search(text):
        found.add("email")
    if any(_cpf(re.sub(r"\D", "", m)) for m in CPF_RE.findall(text)):
        found.add("cpf")
    if any(re.search(r"\D", m) for m in PHONE_RE.findall(text)):
        found.add("phone")
    return found


def _text(value: object) -> str:
    """A field's value as text to look in: a string, a whole number's digits, and what a
    list or an object holds, apart (`\\x00` is neither a digit, a letter nor a space, so no
    pattern runs across it)."""
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, list | dict):
        return "\x00".join(map(_text, value.values() if isinstance(value, dict) else value))
    return ""


def recognised(rec: dict) -> list[tuple[str, str]]:
    """(field, kind) for each kind of personal data recognised in each field of `rec`."""
    out = []
    for name, value in rec.items():
        if name not in STAMPS and (found := kinds(_text(value))):
            out += [(name, k) for k in KINDS if k in found]
    return out


Flags = list[tuple[str, str]]  # (field, kind)
MAX_IDS = 10
MAX_LINES = 10


def told(flagged: list[tuple[int, Flags]], head: str) -> str:
    """What an agent is told about the records it just stored or changed that hold what
    looks like personal data: for each field and kind, the records. Never the values."""
    by: dict[tuple[str, str], list[int]] = {}
    for rid, flags in flagged:
        for f in flags:
            by.setdefault(f, []).append(rid)
    lines = [head]
    for (name, kind), ids in list(by.items())[:MAX_LINES]:
        shown = ", ".join(map(str, ids[:MAX_IDS])) + (
            f" and {len(ids) - MAX_IDS} more" if len(ids) > MAX_IDS else ""
        )
        lines.append(f"- `{name}`: {KINDS[kind]}, in record{'s' if len(ids) > 1 else ''} {shown}")
    if len(by) > MAX_LINES:
        lines.append(f"- and {len(by) - MAX_LINES} more fields")
    lines.append(
        "The store is for what the task needs. Keep these only if your task needs them, and say why when you "
        "hand in your work (the lead: in `finish`'s summary). Otherwise correct each record without them with `store_update` (null removes an "
        "optional field), or remove the record with `store_delete`. When it is not clear whether the task needs "
        "it, keep it."
    )
    return "\n".join(lines)


MAX_LISTED = 20


def listed(found: list[tuple[str, int, str | None, Flags]]) -> str:
    """The records of a task that hold what looks like personal data, as its reviewer is
    shown them: collection, number, task, and which field holds which kind. At most MAX_LISTED."""
    lines = [
        f"- `{name}` record {rid} (task `{task}`): "
        + ", ".join(f"`{f}` ({KINDS[k]})" for f, k in flags)
        for name, rid, task, flags in found[:MAX_LISTED]
    ]
    if len(found) > MAX_LISTED:
        lines.append(f"- and {len(found) - MAX_LISTED} more records, in /task/store")
    return "\n".join(lines)


class StorePersonal:
    lock: threading.Lock
    schema: dict
    # collection -> `_id` -> (the record's task, its flags), for the records stored now that have any
    personal: dict[str, dict[int, tuple[str | None, Flags]]]

    def _index(self, name: str, rec: dict) -> Flags:
        """Note what is recognised in a stored record, and return it."""
        flags = recognised(rec)
        if flags and isinstance(rec.get("_id"), int):
            self.personal.setdefault(name, {})[rec["_id"]] = (rec.get("_task"), flags)
        return flags

    def personal_of(self, task: str) -> list[tuple[str, int, str | None, Flags]]:
        """The stored records of `task` or of its sub-tasks that hold what looks like personal
        data: collection, `_id`, task, flags."""
        with self.lock:
            return [
                (name, rid, by, flags)
                for name, recs in self.personal.items()
                for rid, (by, flags) in sorted(recs.items())
                if by == task or str(by or "").startswith(task + ".")
            ]

    def personal_counts(self) -> dict[str, tuple[int, Counter]]:
        """Collection -> how many of its records hold what looks like personal data, and how
        many hold each kind."""
        with self.lock:
            return {
                name: (
                    len(recs),
                    Counter(k for _, flags in recs.values() for k in {k for _, k in flags}),
                )
                for name, recs in self.personal.items()
                if recs
            }
