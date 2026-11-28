"""`.github/workflows/ci.yml` keeps the promises `CI ok` rests on.

The ruleset on `main` requires `CI ok` alone, so what it vouches for is
whatever its `needs:` lists: a job missing there runs, can fail, and `main`
still takes the merge. A required check that never reports leaves a pull
request pending forever, so the workflow must run for every ready pull
request. Read line by line (the standard library has no YAML parser), which
holds as long as the file keeps the two-space layout it has.
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from tools.ci_paths import JOBS, decide

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RULESET = ROOT / ".github" / "rulesets" / "main.json"
MAKEFILE = ROOT / "Makefile"
OK_JOB = "ok"


def jobs(text: str) -> dict[str, str]:
    """Each job's id and the text of its block, in the file's order."""
    body = text.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([A-Za-z_][\w-]*):\n", body, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


class CiOk(unittest.TestCase):
    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)

    def test_ci_ok_needs_every_other_job(self) -> None:
        self.assertIn(OK_JOB, self.jobs, "ci.yml has no `ok` job")
        needs = re.search(r"^    needs: \[(.*)\]$", self.jobs[OK_JOB], flags=re.MULTILINE)
        self.assertIsNotNone(needs, "`CI ok` must list its needs as [a, b]")
        listed = {name.strip() for name in needs.group(1).split(",")}
        self.assertEqual(
            listed, set(self.jobs) - {OK_JOB}, "list every job under `CI ok`'s needs: in ci.yml"
        )

    def test_the_ruleset_requires_ci_ok_by_its_name(self) -> None:
        # Renaming the job, or the context in the ruleset, unguards `main`.
        name = re.search(r"^    name: (.+)$", self.jobs[OK_JOB], flags=re.MULTILINE)
        rules = json.loads(RULESET.read_text(encoding="utf-8"))["rules"]
        contexts = [
            check["context"]
            for rule in rules
            if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
        ]
        self.assertEqual(name.group(1), "CI ok")
        self.assertIn(name.group(1), contexts)

    def test_ci_ok_reports_when_a_job_fails(self) -> None:
        # Without always() it is skipped after a failure, and GitHub reads a
        # skipped required check as a satisfied one.
        self.assertRegex(self.jobs[OK_JOB], r"\n    if: .*always\(\)")

    def test_each_skippable_job_runs_on_its_own_answer(self) -> None:
        # A typo here skips the job forever, and `CI ok` reads skipped as fine.
        for job in JOBS:
            block = self.jobs[job]
            self.assertIn("    needs: changes\n", block, job)
            self.assertIn(f"    if: needs.changes.outputs.{job} == 'true'\n", block, job)

    def test_every_answer_is_an_output_of_changes(self) -> None:
        for key in decide([]):
            self.assertIn(
                f"      {key}: ${{{{ steps.diff.outputs.{key} || 'true' }}}}",
                self.jobs["changes"],
                key,
            )

    def test_the_diff_keeps_non_ascii_paths_readable(self) -> None:
        self.assertIn("git -c core.quotePath=false diff", self.jobs["changes"])

    def test_every_job_runs_on_the_pinned_image(self) -> None:
        # The sandboxes depend on the image; `ubuntu-latest` moves under them.
        for name, block in self.jobs.items():
            self.assertIn("    runs-on: ubuntu-24.04\n", block, name)

    def test_the_tests_run_on_a_prepared_runner(self) -> None:
        steps = self.jobs["test"]
        prepare = steps.index("uses: ./.github/actions/sandbox-host")
        self.assertLess(prepare, steps.index("run: make test"))


class EachJobRunsMakeTargets(unittest.TestCase):
    """A `run:` that is not `make <target>` is a check only CI has."""

    def test_every_gate_step_is_a_make_target(self) -> None:
        targets = set(re.findall(r"^([a-z][\w-]*):", MAKEFILE.read_text(), flags=re.MULTILINE))
        gates = {"lint", "tools", "test"}
        found = set()
        for name, block in jobs(WORKFLOW.read_text(encoding="utf-8")).items():
            for target in re.findall(r"^        run: make ([\w-]+)", block, flags=re.MULTILINE):
                self.assertIn(
                    target, targets, f"{name} runs make {target}, which the Makefile lacks"
                )
                found.add(target)
        self.assertEqual(found, gates)
        check = re.search(r"^check: (.+)$", MAKEFILE.read_text(), flags=re.MULTILINE)
        self.assertEqual(set(check.group(1).split()), gates, "make check runs what CI runs")


class EveryReadyPullRequestGetsARun(unittest.TestCase):
    def setUp(self) -> None:
        self.triggers = WORKFLOW.read_text(encoding="utf-8").split("\njobs:\n")[0]

    def test_no_path_filter(self) -> None:
        self.assertNotRegex(self.triggers, r"(?m)^\s+paths(-ignore)?:")

    def test_marking_a_draft_ready_starts_a_run(self) -> None:
        self.assertRegex(self.triggers, r"types: \[[^\]]*\bready_for_review\b")

    def test_main_runs_every_night_off_the_hour(self) -> None:
        cron = re.search(r'^    - cron: "(\d+) (\d+) \* \* \*"$', self.triggers, flags=re.MULTILINE)
        self.assertIsNotNone(cron, "ci.yml needs a nightly schedule")
        self.assertNotEqual(cron.group(1), "0")


if __name__ == "__main__":
    unittest.main()
