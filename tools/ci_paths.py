"""Which of `ci.yml`'s jobs a change runs: the one list of paths CI reads.

Every ready pull request and every push to `main` gets a CI run, so that its
final `CI ok` job always reports. What a change skips is a **job**: the first
one, `changes`, pipes the changed paths into this script, and the heavy job
reads the line it prints:

    test=true|false    the tests (`make test`): real sandboxes, minutes

The light jobs (`lint`, `tools`) run on every change. They are seconds, so
they need no answer from here.

A job's patterns are read in order, the last one a path matches decides
whether it counts, and a `!` excludes, which is how GitHub reads a workflow's
`paths:` filter. `*` stops at a `/`, `**` does not. Markdown counts only where
the code reads it: `taskswarm/prompts/system.md` is what every agent is told,
and the tests check what agents are told, so everything under `taskswarm/`
counts, and `tests/test_connectors.py` reads the connectors' cards and lessons.
Before excluding a Markdown file, check that no test reads it; a page the
tests read and this list skips is a change that merges unchecked and turns
`main` red.

Every tracked file is either claimed by a job or listed in `UNGATED`, and
`tools/tests/test_ci_paths.py` holds the repository to that, so a new folder
cannot slip past every gate unnoticed.

An empty or unreadable diff runs everything: there is nothing to say it was
safe to skip.

    git -c core.quotePath=false diff --name-only --no-renames BASE HEAD \
        | python3.14 tools/ci_paths.py
"""

from __future__ import annotations

import sys
from pathlib import PurePosixPath

JOBS: dict[str, tuple[str, ...]] = {
    # The code, its tests and what they run or read: the agents' commands
    # (agent_bin/), the sandboxes' slice (deploy/), the runner's preparation
    # (.github/actions/), and the connectors' cards and lessons, which a test
    # holds to the library's check. A change to the task runner, the
    # dependencies or the workflow can break the tests, and only running them
    # shows it.
    "test": (
        "taskswarm/**",
        "tests/**",
        "connectors/tables/**",
        "connectors/lessons/**",
        "agent_bin/**",
        "deploy/**",
        ".github/actions/**",
        ".github/workflows/ci.yml",
        "Makefile",
        "pyproject.toml",
        "uv.lock",
        ".python-version",
    ),
}

# Tracked files no test reads. A change to only these runs the jobs that run
# on every change (`changes`, `lint`, `tools`, `CI ok`). `tools/` and the
# connectors' scripts are here because the tests import neither: the `tools`
# job tests tools/, and the `lint` job lints both. The connectors' cards and
# lessons are Markdown the tests read, claimed by `test` above. `.githooks/`
# runs only on a developer's commit, and `.git-blame-ignore-revs` only in
# `git blame`.
UNGATED = (
    "**/*.md",
    "LICENSE",
    ".gitignore",
    ".git-blame-ignore-revs",
    ".githooks/**",
    ".claude/hooks/**",
    ".claude/settings.json",
    ".github/dependabot.yml",
    ".github/rulesets/**",
    "connectors/**",
    "services/**",
    "tools/**",
)


def counts(patterns: tuple[str, ...], path: str) -> bool:
    """Whether `path` passes the ordered filter `patterns` spell."""
    result = False
    for pattern in patterns:
        excluded = pattern.startswith("!")
        if PurePosixPath(path).full_match(pattern.removeprefix("!")):
            result = not excluded
    return result


def decide(files: list[str]) -> dict[str, bool]:
    """The `changes` job's answer for a change to `files`."""
    if not files:
        return dict.fromkeys(JOBS, True)
    return {name: any(counts(p, f) for f in files) for name, p in JOBS.items()}


def main(lines: list[str]) -> str:
    """The output lines for the changed paths in `lines`, one per answer."""
    files = [line.strip() for line in lines if line.strip()]
    return "\n".join(f"{k}={str(v).lower()}" for k, v in decide(files).items())


if __name__ == "__main__":
    print(main(sys.stdin.readlines()))
