"""Whether a pull request's independent review happened, and for which head. Pure.

`CLAUDE.md` (*Pull Requests*) sends a change the gates cannot fully judge
through the `independent-review` skill before it merges; which changes is
`tools/review_triggers.py`. The skill's answer is one PR comment headed
`Independent review`. The queue **enforces** that rule, it does not replace
it: a pull request that hits a trigger and has no such comment for its head
is handed back, never merged.

**The record** is a comment whose first line is the heading, alone or with a
short note in parentheses (`## Independent review`, `**Independent review**`,
`## Independent review (second round)`), not a sentence that starts with the
words ("Independent review: pending"), written by the pull
request's author or an assignee: the account the findings are answered from.

**It vouches for one commit**: the next line, `Reviewed head: <full sha>`,
names the head the findings were answered on (that line only, so a quoted or
older SHA further down never stands in for it). A push after it (a fix, a
takeover's commits) makes it stale, and so does a record that names no head.
The one push it survives is a rebase that resolved nothing: the record counts
for a head whose tree is exactly what replaying the named head's change onto
the new head's base gives (`repo.Clone.covers`, a three-way `git merge-tree`
with no checkout), whoever made the rebase. A rebase that had to resolve a
conflict, or any line added, moved or re-indented on the way, gives another
tree, and the review is owed again.

The record is a process guard, not a permission boundary: anyone with write
access can merge by hand. It keeps an honest pipeline from merging a review
that no longer covers the code.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable


def heading(title: str) -> re.Pattern[str]:
    """A record's first line: the title as a heading, alone or with a short
    note in parentheses (`(second round)`)."""
    return re.compile(
        rf"^[#*_\s]*{re.escape(title)}(?:\s*\([^()\n]{{1,60}}\))?[#*_\s.:]*$", re.IGNORECASE
    )


def head_line(label: str) -> re.Pattern[str]:
    """The line under a record's heading naming the commit it vouches for,
    alone (bold or code marks allowed), as a full SHA: a short one names no head."""
    return re.compile(
        rf"^[*_`\s]*{re.escape(label)}[*_`\s]*:[*_`\s]*([0-9a-f]{{40}})[*_`\s.]*$", re.IGNORECASE
    )


# The first line of the comment the `independent-review` skill posts, and the next.
HEADING = heading("independent review")
REVIEWED_HEAD = head_line("reviewed head")

MISSING = (
    "it hits an `independent-review` trigger and has no `Independent review` comment"
    " by its author or an assignee: run the `independent-review` skill and answer it"
    " on the pull request; the queue takes it then."
)


def named(bodies: Iterable[str], title: re.Pattern[str], line: re.Pattern[str]) -> list[str]:
    """The heads the records among `bodies` name, oldest first: a body whose
    first line matches `title`, its next line `line`. A record whose next line
    does not match names `""`, which is no head."""
    heads = []
    for body in bodies:
        lines = [text for text in body.splitlines() if text.strip()] + ["", ""]
        if title.match(lines[0]):
            found = line.match(lines[1])
            heads.append(found.group(1).lower() if found else "")
    return heads


def records(comments: Iterable[tuple[str, ...]], coders: Collection[str]) -> list[str]:
    """The heads the coders' `Independent review` records name, oldest first.

    `comments` are `(login, body, ...)` tuples; `coders` the pull request's
    author and assignees.
    """
    return named((body for login, body, *_ in comments if login in coders), HEADING, REVIEWED_HEAD)


def covered(heads: list[str], head: str, covers: Callable[[str], bool]) -> tuple[bool, str]:
    """Whether the records naming `heads` cover `head`; when not, the newest
    head one names (`""` when none does).

    `covers(sha)` says whether `head` is `sha`'s change replayed onto `head`'s
    base, and nothing else (a rebase that resolved nothing). Only the newest
    record that names a head is asked about; an older one was overtaken by it.
    """
    if head.lower() in heads:
        return True, ""
    last = next((sha for sha in reversed(heads) if sha), "")
    return bool(last) and covers(last), last


def verdict(named: list[str], head: str, covers: Callable[[str], bool]) -> tuple[bool, list[str]]:
    """Whether the records cover `head` ([`covered`]), and, when not, why and what to do."""
    head = head.lower()
    if not named:
        return False, [MISSING]
    ok, last = covered(named, head, covers)
    if ok:
        return True, []
    record = "the newest `Independent review` comment"
    if not last:
        return False, [
            f"{record} names no head: its line under the heading is not"
            " `Reviewed head: <full sha>`.",
            f"The head is {head}: if nothing was pushed after the review was answered,"
            " post the record again naming it; otherwise review the new commits first.",
        ]
    return False, [
        f"{record} names {last}, but the head is {head}, and the change is not the same.",
        "Something was pushed after the review was answered: review the new commits,"
        " then post a record naming the new head (`independent-review`,"
        " *Answering the findings*).",
    ]
