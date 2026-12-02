"""What a pull request owes `tools/regression.py`, read from what it closes. Pure.

A test is owed for every issue it closes that is labelled `fix` ([`fixes`]),
unless its description says why none can, on a line of its own, in a few
words ([`excused`]). [`reading`] says both in one line: CI's `regression` job
records it on its check run, in a notice titled [`READING`], and the merge
queue (`tools/merge_queue/owed.py`) compares it with its own reading at merge
time. Both spell it here, so the two can only disagree about what they read.

Only the standard library: `tools/regression.py` imports this as a script too.
"""

from __future__ import annotations

import re

FIX = "fix"
EXCEPTION = re.compile(
    r"^\s*[-*]?\s*\**no regression test on base\**\s*:(.*)$", re.IGNORECASE | re.MULTILINE
)
REASON_WORDS = 3
# The title of the notice that records what a verdict was reached for, and
# what it records when what the pull request closes could not be read.
READING = "regression reading"
UNREAD = "what it closes could not be read"


def excused(body: str) -> str | None:
    """The reason the description gives for owing no regression test."""
    for reason in EXCEPTION.findall(body or ""):
        if len(re.findall(r"[A-Za-z0-9]{2,}", reason)) >= REASON_WORDS:
            return reason.strip(" *")
    return None


def fixes(issues: dict[int, dict]) -> list[int]:
    """The issues labelled `fix`, from GitHub's REST answers (a pull request's
    number answers too, and is never a fix)."""
    return sorted(
        n
        for n, issue in issues.items()
        if "pull_request" not in issue
        and FIX in [label.get("name") for label in issue.get("labels") or []]
    )


def reading(fixed: list[int], body: str) -> str:
    """What a verdict is reached for: the `fix` issues the pull request closes,
    and whether the description excuses them. The job records it and the
    merge queue compares it with its own reading, so both spell it here."""
    if not fixed:
        return f"it closes no `{FIX}` issue"
    numbers = ", ".join(f"#{n}" for n in fixed)
    return f"it closes {numbers}, labelled `{FIX}`" + ("; excused" if excused(body) else "")
