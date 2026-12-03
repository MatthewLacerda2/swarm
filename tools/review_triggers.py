"""Which `independent-review` triggers a change hits: the one list of their paths.

The `independent-review` skill (*When*) says in words what sends a pull request
to the review before it merges; this file is that list as paths, and the merge
queue reads it (`tools/merge_queue/`): a pull request that hits a trigger merges
only with an `Independent review` comment for its head. So a trigger's paths
change here, and `tools/tests/test_review_triggers.py` fails while the skill's
*When* names a path no trigger here covers, or a trigger here holds a path the
skill does not name: the two say the same thing.

Each trigger is a group of patterns, one file or folder a line. A file split
into several (a module that becomes a package, or a part moved into a file of
its own) adds its new paths to the group of the file it came from, so what the
review guarded stays guarded. `*` stops at a `/`, `**` does not.

Beside the paths, **refactor** is the `refactor` label (on the pull request or
an issue it closes), or more than [`REFACTOR_LINES`] lines added.

What it cannot see (code moved between files in a small diff, a gate that
starts reading a file not listed here) is still for the session that labels
the pull request to catch, reading the diff: this is the floor under that
judgement, not the whole of it.

    git diff --name-only origin/main...HEAD | python3.14 -m tools.review_triggers
"""

from __future__ import annotations

import sys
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
    # The system prompt, the tools and the assignments every agent is given.
    "what agents are told": (
        "taskswarm/prompts/**",
        "taskswarm/prompts.py",
        "taskswarm/assignments.py",
        "taskswarm/tools.py",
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


def hits(
    paths: list[str], additions: int = 0, labels: list[str] | tuple[str, ...] = ()
) -> list[str]:
    """The triggers a change hits, each with what tripped it; empty when none."""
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


def main(lines: list[str]) -> str:
    """The triggers the changed paths in `lines` hit, one per line."""
    paths = [line.strip() for line in lines if line.strip()]
    return "\n".join(hits(paths)) or "no trigger: the review is not required."


if __name__ == "__main__":
    print(main(sys.stdin.readlines()))
