"""`tools/ci_paths.py`: what each change runs, and that every tracked file is placed."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

from tools.ci_paths import JOBS, UNGATED, counts, decide, main

ROOT = Path(__file__).resolve().parents[2]


def tracked_files() -> list[str]:
    return subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()


def runs(*files: str) -> dict[str, bool]:
    return decide(list(files))


class WhatAChangeRuns(unittest.TestCase):
    def test_markdown_only_skips_the_tests(self) -> None:
        self.assertEqual(runs("README.md", "CLAUDE.md", "connectors/README.md"), {"test": False})

    def test_the_connectors_cards_and_lessons_run_the_tests(self) -> None:
        # Markdown, but tests/test_connectors.py holds them to the library's check.
        for path in ("connectors/tables/anp/fuel-stations.md", "connectors/lessons/ans.md"):
            self.assertEqual(runs(path), {"test": True}, path)

    def test_the_system_prompt_runs_the_tests(self) -> None:
        # Markdown, but it is what every agent is told, and the tests check that.
        self.assertEqual(runs("taskswarm/prompts/system.md"), {"test": True})

    def test_code_tests_and_what_they_run_run_the_tests(self) -> None:
        for path in (
            "taskswarm/sandbox.py",
            "tests/conftest.py",
            "agent_bin/search",
            "deploy/task-swarm.slice",
            ".github/actions/sandbox-host/action.yml",
            ".github/workflows/ci.yml",
            "Makefile",
            "pyproject.toml",
            "uv.lock",
            ".python-version",
        ):
            self.assertEqual(runs(path), {"test": True}, path)

    def test_tools_connectors_and_settings_skip_the_tests(self) -> None:
        # The tests import neither tools/ nor connectors/; `lint` and `tools`
        # run on every change and cover them.
        for path in (
            "tools/house_lint.py",
            "connectors/convert.py",
            "services/searxng/docker-compose.yml",
            ".github/dependabot.yml",
            ".githooks/pre-commit",
        ):
            self.assertEqual(runs(path), {"test": False}, path)

    def test_one_file_that_counts_is_enough(self) -> None:
        self.assertEqual(runs("README.md", "taskswarm/store.py"), {"test": True})

    def test_an_empty_diff_runs_everything(self) -> None:
        self.assertEqual(runs(), {"test": True})

    def test_output_is_one_line_per_answer(self) -> None:
        self.assertEqual(main(["README.md\n", "\n"]), "test=false")
        self.assertEqual(main(["taskswarm/run.py\n", "README.md\n"]), "test=true")


class Patterns(unittest.TestCase):
    def test_the_last_matching_pattern_decides(self) -> None:
        patterns = ("docs/**", "!**/*.md", "docs/read.md")
        self.assertTrue(counts(patterns, "docs/a/b.txt"))
        self.assertFalse(counts(patterns, "docs/skip.md"))
        self.assertTrue(counts(patterns, "docs/read.md"))

    def test_a_single_star_stops_at_a_slash(self) -> None:
        self.assertTrue(counts(("*.toml",), "pyproject.toml"))
        self.assertFalse(counts(("*.toml",), "taskswarm/config.local.example.toml"))


class EveryTrackedFileIsPlaced(unittest.TestCase):
    """A file no job claims and `UNGATED` does not list would change with no
    gate running for it. New folders have to be placed on purpose."""

    def test_every_tracked_file_is_claimed_or_ungated(self) -> None:
        tracked = tracked_files()
        self.assertIn("Makefile", tracked, "git ls-files found nothing it should")
        stray = [
            path
            for path in tracked
            if not counts(UNGATED, path) and not any(counts(p, path) for p in JOBS.values())
        ]
        self.assertEqual(stray, [], "add these to a job or to UNGATED in tools/ci_paths.py")

    def test_every_pattern_still_matches_something(self) -> None:
        tracked = tracked_files()
        for pattern in (*UNGATED, *(p for patterns in JOBS.values() for p in patterns)):
            self.assertTrue(
                any(counts((pattern,), path) for path in tracked),
                f"tools/ci_paths.py lists {pattern}, which matches no tracked file: remove it",
            )


if __name__ == "__main__":
    unittest.main()
