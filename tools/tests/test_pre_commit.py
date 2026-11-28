"""`make pre-commit`, what the hook runs: the docs lint first, on every commit.

A new or grown `CLAUDE.md` or skill is judged when it is committed, so the docs
lint runs whatever the commit stages, Markdown alone included, and before the
lint gate. Read from the Makefile and from `make -n` on a commit that skips the
lint gate: `make -n` still runs a recipe line that calls `$(MAKE)`, and the
lint gate's needs uv, which the `tools` job does not install.
"""

from __future__ import annotations

import os
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MAKEFILE = ROOT / "Makefile"
DOCS_LINT = "-m tools.docs_lint"


def planned(scope: str) -> list[str]:
    """The commands `make pre-commit` would run for a commit of `scope`."""
    env = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS")}
    done = subprocess.run(
        ["make", "-n", "--no-print-directory", "pre-commit", f"PRE_COMMIT_SCOPE={scope}"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.splitlines()


class PreCommit(unittest.TestCase):
    def test_a_commit_of_markdown_alone_still_runs_the_docs_lint(self) -> None:
        lines = planned("skip")
        self.assertTrue(any(DOCS_LINT in line for line in lines), lines)

    def test_the_docs_lint_runs_before_the_lint_gate(self) -> None:
        # A prerequisite runs before the recipe, whose first branch is the gate.
        rule = re.search(r"^pre-commit:(.*)$", MAKEFILE.read_text(), flags=re.MULTILINE)
        self.assertIsNotNone(rule, "the Makefile has no pre-commit rule")
        self.assertEqual(rule.group(1).split()[:1], ["docs-lint"])
        lines = planned("skip")
        docs = next(i for i, line in enumerate(lines) if DOCS_LINT in line)
        gate = next(i for i, line in enumerate(lines) if "lint skipped" in line)
        self.assertLess(docs, gate)


if __name__ == "__main__":
    unittest.main()
