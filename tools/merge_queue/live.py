"""Whether a pull request that changes the `anthropic` SDK had its live check, and on which head. Pure.

The tests drive every run with a scripted model, so a green CI says nothing
about whether a new SDK still streams, reports usage and reports the cache
the way the budget is settled from. `make live-check` asks the real API, for
a few cents, quoted first and sent only on a `y` typed at a terminal: never
in CI and never on an agent's initiative. So a pull request that changes the
**resolved** version of `anthropic` (`uv.lock` at its head against its merge
base with `main`: what `uv run --locked` installs) merges only once a person
has run it on that head and said so on the pull request. It holds whoever
wrote the pull request, Dependabot included.

**The record** is a comment whose first line is the heading `Live check`,
alone or with a short note in parentheses (`## Live check`,
`**Live check (second run)**`), and whose next line is
`Checked head: <full sha>`, the head the run was made on. What it showed (the
run's id, its cost) may follow. It is posted only for a run that worked; one
that failed is said in an ordinary comment. Its writer is a person of the
repository: GitHub's `author_association` is `OWNER`, `MEMBER` or
`COLLABORATOR`, so a passer-by's comment on a public pull request counts for
nothing, and neither does a bot's.

**It vouches for one commit**, as the independent review's record does
(`review.py`): a push after it owes a new run, except a rebase that resolved
nothing (`repo.Clone.covers`), which replays the same lock onto a newer
`main`. A rebase that touched `uv.lock` gives another tree, and the run is
owed again.

Like the review's, the record is a process guard, not a permission boundary.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Iterable

from tools.merge_queue import review

SDK = "anthropic"
LOCK = "uv.lock"
PEOPLE = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
HEADING = review.heading("live check")
CHECKED_HEAD = review.head_line("checked head")
# What `version` answers for a lock `tomllib` cannot read: never equal to a
# version, so a broken lock is owed a check rather than waved through.
UNREADABLE = f"an unreadable {LOCK}"


def version(lock: str | None) -> str | None:
    """The version of `anthropic` a `uv.lock` resolves; `None` without one."""
    if lock is None:
        return None
    try:
        packages = tomllib.loads(lock).get("package", [])
    except tomllib.TOMLDecodeError:
        return UNREADABLE
    found = (p.get("version") for p in packages if isinstance(p, dict) and p.get("name") == SDK)
    return next(found, None)


def change(base: str | None, head: str | None) -> tuple[str, str] | None:
    """The SDK's version at the merge base and at the head, as words, when
    they differ; `None` when the pull request leaves it as it was."""
    old, new = version(base), version(head)
    if old == new:
        return None
    return old or "none", new or "none"


def records(comments: Iterable[tuple[str, ...]]) -> list[str]:
    """The heads the people's `Live check` records name, oldest first.

    `comments` are `(login, body, association)` tuples; one without an
    association was written by nobody the repository knows.
    """
    bodies = (c[1] for c in comments if len(c) > 2 and c[2].upper() in PEOPLE)
    return review.named(bodies, HEADING, CHECKED_HEAD)


def command(number: int, head: str) -> str:
    """The live check on `head`, from the clone's root: a detached worktree of
    that commit (named for it, so a later head gets its own), where
    `uv run --locked` installs the lock it carries."""
    where = f".claude/worktrees/live-check-{number}-{head[:7]}"
    return (
        f"git fetch origin pull/{number}/head && git worktree add --detach {where} {head}"
        f" && make -C {where} live-check"
    )


def verdict(
    moved: tuple[str, str],
    named: list[str],
    number: int,
    head: str,
    covers: Callable[[str], bool],
) -> tuple[bool, list[str]]:
    """Whether a pull request moving the SDK (`moved`, from `change`) has a
    record covering `head`, and, when not, what is missing and the command."""
    ok, last = review.covered(named, head, covers)
    if ok:
        return True, []
    old, new = moved
    head = head.lower()
    if not named:
        why = "no `Live check` record names its head"
    elif not last:
        why = (
            "the newest `Live check` record names no head"
            " (its next line is not `Checked head: <full sha>`)"
        )
    else:
        why = (
            f"the newest `Live check` record names {last},"
            " and the change since is not a clean rebase"
        )
    return False, [
        f"it changes `{SDK}` in `{LOCK}` from {old} to {new}, and {why}: the tests"
        " cannot tell whether the new SDK still works against the real API.",
        f"A person runs the live check on {head} (it quotes the cost and asks before"
        " it sends anything), from the clone's root:",
        f"    {command(number, head)}",
        "and, if the run worked, comments on the pull request: first line `## Live check`,"
        f" next line `Checked head: {head}`, then the run's id and what it showed.",
    ]
