"""Which `independent-review` triggers a change hits: the one list of their paths.

The `independent-review` skill (*When*) says in words what sends a pull request
to the review before it merges; this file is that list as paths, and the merge
queue reads it (`tools/merge_queue/`): a pull request that hits a trigger merges
only with an `Independent review` comment for its head, carrying the reviewer's
verdict (`tools/merge_queue/review.py`). So a trigger's paths change here, and
`tools/tests/test_review_triggers.py` fails while the skill's *When* names a
path no trigger here covers, or a trigger here holds a path the skill does not
name: the two say the same thing.

Each trigger is a group of patterns, one file or folder a line. A file split
into several (a module that becomes a package, or a part moved into a file of
its own) adds its new paths to the group of the file it came from, so what the
review guarded stays guarded. `*` stops at a `/`, `**` does not.

Beside the paths, two triggers look at more than a file's name:

- **CI and the gates** counts `pyproject.toml` only when something other than
  a dependency's version changes there ([`gated`]): a new version is not a CI
  change, a dependency added or removed is one (the test gate installs it, and
  pytest loads any plugin it brings). Workflows count whatever changes: a new
  version of an action is new code running in CI;
- **refactor** is the `refactor` label (on the pull request or an issue it
  closes), or more than [`REFACTOR_LINES`] lines added.

What it cannot see (code moved between files in a small diff, a gate that
starts reading a file not listed here) is still for the session that labels
the pull request to catch, reading the diff: this is the floor under that
judgement, not the whole of it.

Run on a branch it names the triggers and the effort the review runs at
([`level`]), asking git what the queue asks, so the two agree. Only a
`refactor` label is the queue's alone to know:

    python3.14 -m tools.review_triggers          # the commits of `HEAD`
    python3.14 -m tools.review_triggers <head>   # any commit, e.g. `FETCH_HEAD`

For paths not written yet (an issue's plan), it answers by path alone, with no
level, so `pyproject.toml` is a trigger there:

    python3.14 -m tools.review_triggers --paths <path>...
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import PurePosixPath

TRIGGERS: dict[str, tuple[str, ...]] = {
    # What keeps an agent inside its folder, and the test that tries to get out.
    "the sandbox and file safety": (
        "taskswarm/sandbox.py",
        "taskswarm/confinement.py",
        "taskswarm/terminal.py",
        "taskswarm/safeio.py",
        "tests/test_sandbox_escape.py",
        "agent_bin/**",
        "deploy/**",
    ),
    # The checks every plan and every store write passes, the tools that
    # enforce who may do what, and the channels (a post wakes nobody and
    # changes no task).
    "the gates on the plan and the store": (
        "taskswarm/plan.py",
        "taskswarm/store.py",
        "taskswarm/observations.py",
        "taskswarm/corrections.py",
        "taskswarm/derivations.py",
        "taskswarm/personal.py",
        "taskswarm/copies.py",
        "taskswarm/schema.py",
        "taskswarm/handlers.py",
        "taskswarm/hand_in.py",
        "taskswarm/store_tools.py",
        "taskswarm/channels.py",
    ),
    # Who runs when, on what model, what it may spend (an agent's calls limit
    # and the reservation before each call among it), and what a killed run
    # resumes from.
    "the schedule and the money": (
        "taskswarm/orchestrator.py",
        "taskswarm/agent.py",
        "taskswarm/task_job.py",
        "taskswarm/final_review.py",
        "taskswarm/progress.py",
        "taskswarm/run.py",
        "taskswarm/config.py",
        "taskswarm/llm.py",
        "taskswarm/searches.py",
        "taskswarm/db.py",
    ),
    # The system prompt, the tools and the assignments every agent is given,
    # and the head of a data library's generated list of tables, which every
    # agent of a run given that library reads in its system prompt, and what
    # writes it and keeps it from changing under a run that can still resume;
    # and what drafts a table's card, whose placeholders the check must refuse.
    "what agents are told": (
        "taskswarm/prompts/**",
        "taskswarm/prompts.py",
        "taskswarm/assignments.py",
        "taskswarm/planner.py",
        "taskswarm/tools.py",
        "taskswarm/library.py",
        "taskswarm/library_write.py",
        "taskswarm/library_draft.py",
    ),
    # The workflows and the protection on `main`, the task runner, the
    # repository tools (a gate of their own), the hooks, the project file that
    # holds the lint and test settings, and the one Python every gate runs on.
    # And what Claude Code enforces in a session: the permission rules and the
    # hooks it runs after an edit.
    "CI and the gates": (
        ".github/**",
        "Makefile",
        "tools/**",
        ".githooks/**",
        ".claude/settings.json",
        ".claude/hooks/**",
        "pyproject.toml",
        ".python-version",
    ),
}

REFACTOR_LINES = 1000
REFACTOR_LABEL = "refactor"


def matches(patterns: tuple[str, ...], path: str) -> bool:
    """Whether `path` matches any of `patterns`."""
    return any(PurePosixPath(path).full_match(pattern) for pattern in patterns)


# `pyproject.toml` holds the gates' settings beside the lists of dependencies.
# Only a dependency's version drops out, in every list (`[project]`'s
# `dependencies`, each extra, each dependency group): a name, an extra, a
# marker or a URL added, removed or changed counts, since the test gate
# installs it and pytest loads any plugin it brings. Everything else counts.
PYPROJECT = "pyproject.toml"
# A requirement as PEP 508 writes it: a name, its extras, the versions it
# asks for, then a marker (`; python_version < "3.15"`) or an `@ url`.
REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][\w.-]*)\s*(\[[^\]]*\])?\s*[^;@]*(.*)", re.DOTALL)


def unversioned(requirement: object) -> object:
    """A requirement without the versions it asks for; anything else (an
    `include-group` table) as it is."""
    found = REQUIREMENT.fullmatch(requirement) if isinstance(requirement, str) else None
    if found is None:
        return requirement
    name, extras, rest = found.groups()
    return (name, (extras or "").replace(" ", ""), rest.strip())


def unversioned_all(lists: object) -> object:
    """A table of lists of requirements (the extras, the dependency groups),
    each without its versions; anything else as it is."""
    if not isinstance(lists, dict):
        return lists
    return {
        name: [unversioned(r) for r in group] if isinstance(group, list) else group
        for name, group in lists.items()
    }


def gate_part(pyproject: str) -> dict:
    """What the gates read of a `pyproject.toml`: all of it, with the versions
    taken out of every list of dependencies."""
    data = tomllib.loads(pyproject)
    project = data.get("project")
    if isinstance(project, dict):
        extras = project.get("optional-dependencies")
        if extras is not None:
            project["optional-dependencies"] = unversioned_all(extras)
        if isinstance(project.get("dependencies"), list):
            project["dependencies"] = [unversioned(r) for r in project["dependencies"]]
    if "dependency-groups" in data:
        data["dependency-groups"] = unversioned_all(data["dependency-groups"])
    return data


def gated(before: str | None, after: str | None) -> bool:
    """Whether a `pyproject.toml` change touches something the gates read.

    `before` and `after` are the file at the merge base and at the head, `None`
    where git has no such file. A side that is missing or does not parse counts
    as a change: failing safe sends a pull request to review, never past it.
    """
    if before is None or after is None:
        return True
    try:
        return gate_part(before) != gate_part(after)
    except tomllib.TOMLDecodeError:
        return True


# The files on a trigger's list whose change counts only when their gate part
# moves, each with the judge that reads both sides.
GATED: dict[str, Callable[[str | None, str | None], bool]] = {PYPROJECT: gated}


def ungated(paths: list[str], sides: Callable[[str], tuple[str | None, str | None]]) -> list[str]:
    """The [`GATED`] files among `paths` whose gate part did not move.

    `sides(path)` is the file at the merge base and at the head; it is asked
    only for a [`GATED`] file the change holds.
    """
    return [path for path, moved in GATED.items() if path in paths and not moved(*sides(path))]


def hits(
    paths: list[str],
    additions: int = 0,
    labels: list[str] | tuple[str, ...] = (),
    quiet: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """The triggers a change hits, each with what tripped it; empty when none.

    `quiet` are the files [`ungated`] found: they count for no trigger. Left
    out, a [`GATED`] file counts by its path alone.
    """
    paths = [path for path in paths if path not in quiet]
    found = []
    for trigger, patterns in TRIGGERS.items():
        touched = sorted(p for p in paths if matches(patterns, p))
        if touched:
            more = f" (+{len(touched) - 3} more)" if len(touched) > 3 else ""
            found.append(f"{trigger}: {', '.join(touched[:3])}{more}")
    if REFACTOR_LABEL in labels:
        found.append(f"refactor: labelled `{REFACTOR_LABEL}`")
    elif additions > REFACTOR_LINES:
        found.append(f"refactor: {additions} lines added (over {REFACTOR_LINES})")
    return found


# A review is cheaper at `medium`, and loses little there when the change is
# small and keeps clear of the two places where a missed bug does the most
# harm: an agent let out of its folder, or the user's money spent.
MEDIUM_UNDER_LINES = 450
ALWAYS_HIGH = ("the sandbox and file safety", "the schedule and the money")


def level(found: list[str], changed: int) -> str:
    """The effort the review runs at: `high`, or `medium` for a lighter change.

    `found` is what [`hits`] returned; `changed` the lines added and removed.
    """
    hit = {line.split(":")[0] for line in found}
    if hit & set(ALWAYS_HIGH):
        return "high"
    return "medium" if changed < MEDIUM_UNDER_LINES else "high"


# A diff this file or the queue parses is git's own, whatever this machine's
# config says: no external or text-converting diff, no colour, no renames, and
# the `a/` and `b/` prefixes git prints by default (`diff.noprefix` and
# `diff.mnemonicPrefix` would change them).
PLAIN_DIFF = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--no-renames",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)
UPSTREAM = "origin/main"
NO_TRIGGER = "no trigger: the review is not required, unless a `refactor` label asks for it."


def report(
    paths: list[str], added: int, removed: int, quiet: list[str] | tuple[str, ...] = ()
) -> str:
    """The triggers hit, one per line, then the level; or that there is none."""
    found = hits(paths, added, (), quiet)
    if not found:
        return NO_TRIGGER
    return "\n".join([*found, f"level: {level(found, added + removed)}"])


def main(head: str = "HEAD", cwd: str = ".") -> str:
    """[`report`] for `head` against its merge base with `origin/main`.

    Only what is committed counts. It gathers what the merge queue gathers
    (`tools/merge_queue/judge.py`): the paths, and both sides of each
    [`GATED`] file the change holds. The lines are `git diff --numstat`'s,
    which match GitHub's `additions`, the queue's count, except for a renamed
    file: with `--no-renames` it counts as all its lines removed and added,
    where GitHub counts only its edits, so a large move may be a `refactor`
    here and not to the queue.
    """

    def git(*args: str) -> subprocess.CompletedProcess:
        command = ["git", "-c", "core.quotePath=false", *args]
        return subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)

    def ask(*args: str) -> str:
        done = git(*args)
        if done.returncode != 0:
            raise SystemExit(f"review-triggers: git {args[0]} failed: {done.stderr.strip()}")
        return done.stdout

    def show(rev: str, path: str) -> str | None:
        done = git("show", f"{rev}:{path}")
        return done.stdout if done.returncode == 0 else None

    def sides(path: str) -> tuple[str | None, str | None]:
        return show(ask("merge-base", UPSTREAM, head).strip(), path), show(head, path)

    out = ask("diff", *PLAIN_DIFF, "--numstat", f"{UPSTREAM}...{head}")
    rows = [line.split("\t", 2) for line in out.splitlines()]
    paths = [path for _, _, path in rows]
    added = sum(int(row[0]) for row in rows if row[0].isdigit())
    removed = sum(int(row[1]) for row in rows if row[1].isdigit())
    return report(paths, added, removed, ungated(paths, sides))


def planned(paths: list[str]) -> str:
    """The triggers paths not yet written would hit, by path alone."""
    return "\n".join(hits(paths)) or NO_TRIGGER


if __name__ == "__main__":
    asked = sys.argv[1:]
    print(planned(asked[1:]) if asked[:1] == ["--paths"] else main(*asked[:1]))
