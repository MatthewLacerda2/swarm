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

**It carries the reviewer's verdict**: the line after `Reviewed head:` is
`Verdict: blocks` or `Verdict: does not block`, the line the last round's
report ended with (`.claude/agents/reviewer.md`). Earlier rounds' verdicts
may follow further down, for people; the queue reads that line only, and
takes either value: a `blocks` round whose fixes added no logic ends the
review (`independent-review`, *Answering the findings*), and whether its
findings were fixed is the record's own word, which a second line in another
format would not make truer. A record without the line is refused, unless it
was posted before `main` told the reviewer to give one ([`TOLD`]): a review
answered before that has no verdict to copy.

The record is a process guard, not a permission boundary: anyone with write
access can merge by hand. It keeps an honest pipeline from merging a review
that no longer covers the code.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime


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
# The line after that: the reviewer's verdict on the last round, alone (bold or
# code marks allowed).
BLOCKS, CLEAR = "blocks", "does not block"
VERDICT = re.compile(
    rf"^[*_`\s]*verdict[*_`\s]*:[*_`\s]*({BLOCKS}|{CLEAR})[*_`\s.]*$", re.IGNORECASE
)
# Where `main` tells the reviewer to end its report with a verdict, and the
# words that tell it: a record posted before `main` first held them is taken
# without one. Once no open pull request holds such a record, this and
# [`predates`] can go.
TOLD = (".claude/agents/reviewer.md", f"Verdict: {CLEAR}")

MISSING = (
    "it hits an `independent-review` trigger and has no `Independent review` comment"
    " by its author or an assignee: run the `independent-review` skill and answer it"
    " on the pull request; the queue takes it then."
)


def top(body: str, count: int) -> list[str]:
    """The first `count` lines of `body` that are not blank, `""` past its end."""
    lines = [text for text in body.splitlines() if text.strip()]
    return (lines + [""] * count)[:count]


def named(bodies: Iterable[str], title: re.Pattern[str], line: re.Pattern[str]) -> list[str]:
    """The heads the records among `bodies` name, oldest first: a body whose
    first line matches `title`, its next line `line`. A record whose next line
    does not match names `""`, which is no head."""
    heads = []
    for body in bodies:
        first, second = top(body, 2)
        if title.match(first):
            found = line.match(second)
            heads.append(found.group(1).lower() if found else "")
    return heads


@dataclass(frozen=True)
class Record:
    """One `Independent review` comment, as the queue reads it."""

    head: str  # the head it names; `""` when its line names none
    verdict: str  # [`BLOCKS`] or [`CLEAR`]; `""` when the line after the head is not one
    posted: str = ""  # when GitHub says it was posted (ISO 8601); `""` when not known


def records(comments: Iterable[tuple[str, ...]], coders: Collection[str]) -> list[Record]:
    """The coders' `Independent review` records, oldest first.

    `comments` are `(login, body, association, posted)` tuples, the last two
    optional; `coders` the pull request's author and assignees.
    """
    found = []
    for login, body, *more in comments:
        first, second, third = top(body, 3)
        if login not in coders or not HEADING.match(first):
            continue
        head, verdict = REVIEWED_HEAD.match(second), VERDICT.match(third)
        found.append(
            Record(
                head.group(1).lower() if head else "",
                verdict.group(1).lower() if verdict else "",
                more[1] if len(more) > 1 else "",
            )
        )
    return found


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


def predates(posted: str, told: str | None) -> bool:
    """Whether a record posted at `posted` came before `main` told the
    reviewer to give a verdict, at `told` (`None`: it has not yet). A record
    whose time is not known never does."""
    if told is None:
        return True
    return bool(posted) and datetime.fromisoformat(posted) < datetime.fromisoformat(told)


def stands(
    found: list[Record],
    head: str,
    covers: Callable[[str], bool],
    told: Callable[[], str | None],
) -> tuple[bool, list[str]]:
    """Whether the records cover `head` ([`covered`]) with a verdict, and, when
    not, why and what to do.

    The record judged is the newest naming `head`, or else the newest naming
    a head, when `covers` says `head` is that head's change. `told()` is when
    `main` first held [`TOLD`] ([`predates`]); it is asked only of a record
    without a verdict.
    """
    head = head.lower()
    if not found:
        return False, [MISSING]
    heads = [record.head for record in found]
    ok, last = covered(heads, head, covers)
    record = "the newest `Independent review` comment"
    if not ok and not last:
        return False, [
            f"{record} names no head: its line under the heading is not"
            " `Reviewed head: <full sha>`.",
            f"The head is {head}: if nothing was pushed after the review was answered,"
            " post the record again naming it; otherwise review the new commits first.",
        ]
    if not ok:
        return False, [
            f"{record} names {last}, but the head is {head}, and the change is not the same.",
            "Something was pushed after the review was answered: review the new commits,"
            " then post a record naming the new head (`independent-review`,"
            " *Answering the findings*).",
        ]
    judged = next(r for r in reversed(found) if r.head == (last or head))
    if judged.verdict or predates(judged.posted, told()):
        return True, []
    return False, [
        f"{record} naming {judged.head} carries no verdict: its line under"
        f" `Reviewed head:` is not `Verdict: {BLOCKS}` or `Verdict: {CLEAR}`.",
        "Put the last review round's verdict there, the line the reviewer's report"
        " ends with: an edit of the comment is enough (`independent-review`,"
        " *Answering the findings*).",
    ]
