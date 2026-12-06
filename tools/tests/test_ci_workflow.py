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
from tools.merge_queue import owed
from tools.regression import OUTPUTS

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
        assert needs is not None, "`CI ok` must list its needs as [a, b]"
        listed = {name.strip() for name in needs.group(1).split(",")}
        self.assertEqual(
            listed, set(self.jobs) - {OK_JOB}, "list every job under `CI ok`'s needs: in ci.yml"
        )

    def test_the_ruleset_requires_ci_ok_by_its_name(self) -> None:
        # Renaming the job, or the context in the ruleset, unguards `main`.
        name = re.search(r"^    name: (.+)$", self.jobs[OK_JOB], flags=re.MULTILINE)
        assert name is not None, "`CI ok` has no `name:`"
        rules = json.loads(RULESET.read_text(encoding="utf-8"))["rules"]
        contexts = [
            check["context"]
            for rule in rules
            if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
        ]
        self.assertEqual(name.group(1), "CI ok")
        self.assertIn(name.group(1), contexts)

    def test_the_ruleset_blocks_a_force_push_onto_main_and_its_deletion(self) -> None:
        # The lock `.claude/settings.json`'s deny rules cannot be: a pattern
        # does not see which branch a bare `git push --force-with-lease` moves.
        rules = json.loads(RULESET.read_text(encoding="utf-8"))["rules"]
        self.assertLessEqual({"non_fast_forward", "deletion"}, {rule["type"] for rule in rules})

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
        for job, run in (("test", "run: make test"), ("regression", "run: make regression-run")):
            steps = self.jobs[job]
            prepare = steps.index("uses: ./.github/actions/sandbox-host")
            self.assertLess(prepare, steps.index(run), job)

    def test_regression_runs_on_ready_pull_requests_only(self) -> None:
        # A push to `main` has no description to read; a draft checks nothing.
        block = self.jobs["regression"]
        condition = re.search(r"^    if: (.+)$", block, flags=re.MULTILINE)
        assert condition is not None, "`regression` has no `if:`"
        self.assertIn("github.event_name == 'pull_request'", condition.group(1))
        self.assertIn("!github.event.pull_request.draft", condition.group(1))

    def test_regression_reads_only_what_plan_writes(self) -> None:
        # A misspelt output is never `true`, so its step would never run.
        used = set(re.findall(r"steps\.plan\.outputs\.(\w+)", self.jobs["regression"]))
        self.assertTrue(used)
        self.assertLessEqual(used, set(OUTPUTS))

    def test_the_queue_finds_the_regression_job_by_its_name(self) -> None:
        # Its check run is named for the job: the queue reads its verdict by it.
        self.assertIn(owed.JOB.context, self.jobs)
        self.assertNotRegex(self.jobs[owed.JOB.context], r"(?m)^    name:")
        rules = json.loads(RULESET.read_text(encoding="utf-8"))["rules"]
        apps = {
            check.get("integration_id")
            for rule in rules
            if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
        }
        self.assertEqual(apps, {owed.JOB.app})

    def test_regression_runs_the_pull_requests_code_with_a_read_only_token(self) -> None:
        # `plan` runs the pull request's own Makefile and tools/regression.py
        # with the token; the step that runs its tests gets none.
        block = self.jobs["regression"]
        permissions = re.search(r"\n    permissions:\n((?:      .*\n)+)", block)
        assert permissions is not None, "`regression` has no `permissions:`"
        grants = permissions.group(1).split()
        self.assertEqual(set(grants[1::2]), {"read"}, grants)
        steps = block.split("\n      - ")
        # Any token, under any name: `github.token`, or a secret.
        token = re.compile(r"^\s+[\w-]+: .*\b(?:github\.token|secrets\.)", re.MULTILINE)
        tokened = [step.splitlines()[0] for step in steps if token.search(step)]
        self.assertEqual(tokened, ["name: Does this pull request owe a regression test?"])


# The steps that run a command and are not a gate, by job and step name: the
# decision which jobs run, and `CI ok`'s reading of the others. Anything else a
# job runs must be one make target, or it is a check only CI has.
NOT_GATES = {
    ("changes", "Decide which jobs run"),
    ("ok", "Every job passed, or had nothing to check"),
}
GATES = {"lint", "tools", "test"}
# What CI runs beside the gates: the regression check, which needs a pull
# request's description and so is not part of `make check`.
CI_TARGETS = GATES | {"regression-plan", "regression-run"}
# One make target, with variables only: `make lint TOOLS_PYTHON=python`.
ONE_TARGET = re.compile(r"make ([\w-]+)(?: [A-Z_]+=[^\s;&|]+)*")


def steps(block: str) -> list[tuple[str, str | None]]:
    """Each step of a job's block: its name (or its `uses:`) and its command."""
    out = []
    for step in re.split(r"^      - ", block, flags=re.MULTILINE)[1:]:
        name = re.search(r"^(?:\s*)name: (.+)$", step, flags=re.MULTILINE)
        uses = re.search(r"^(?:\s*)uses: (.+)$", step, flags=re.MULTILINE)
        run = re.search(r"^\s*run: (.*)$((?:\n {10,}.*|\n\s*$)*)", step, flags=re.MULTILINE)
        command = None
        if run:
            command = run.group(2) if run.group(1).strip() in ("|", ">", ">-") else run.group(1)
            command = command.strip()
        label = name or uses
        assert label is not None, f"a step with neither `name:` nor `uses:`: {step!r}"
        out.append((label.group(1).strip(), command))
    return out


class EachJobRunsMakeTargets(unittest.TestCase):
    """A `run:` that is not one `make <target>` is a check only CI has."""

    def setUp(self) -> None:
        self.jobs = jobs(WORKFLOW.read_text(encoding="utf-8"))
        self.targets = set(re.findall(r"^([a-z][\w-]*):", MAKEFILE.read_text(), flags=re.MULTILINE))

    def gate_targets(self, workflow_jobs: dict[str, str]) -> list[str]:
        """The make target of every command step, failing on any step that is not one."""
        found = []
        for job, block in workflow_jobs.items():
            for name, command in steps(block):
                if command is None or (job, name) in NOT_GATES:
                    continue
                one = ONE_TARGET.fullmatch(command)
                assert one is not None, (
                    f"{job} / {name} runs {command!r}: a gate step is one make target "
                    "(put the check in the Makefile), or, for a step that is not a gate, "
                    "name it in NOT_GATES in tools/tests/test_ci_workflow.py"
                )
                self.assertIn(one.group(1), self.targets, f"{job} runs a target the Makefile lacks")
                found.append(one.group(1))
        return found

    def test_every_command_step_is_one_make_target(self) -> None:
        self.assertEqual(set(self.gate_targets(self.jobs)), CI_TARGETS)

    def test_make_check_runs_what_ci_runs(self) -> None:
        check = re.search(r"^check: (.+)$", MAKEFILE.read_text(), flags=re.MULTILINE)
        assert check is not None, "the Makefile has no `check:` rule"
        self.assertEqual(set(check.group(1).split()), GATES)

    def test_every_step_named_as_not_a_gate_still_exists(self) -> None:
        named = {(job, name) for job, block in self.jobs.items() for name, _ in steps(block)}
        self.assertLessEqual(NOT_GATES, named, "remove the stale entry from NOT_GATES")

    def test_a_command_beside_the_target_is_flagged(self) -> None:
        for command in (
            "make test && pytest -k x",
            "uv run mypy .",
            "make lint; ruff check .",
            "make lint tools",
        ):
            block = f"    steps:\n      - name: Gate\n        run: {command}\n"
            with self.subTest(command=command), self.assertRaises(AssertionError):
                self.gate_targets({"lint": block})

    def test_a_command_in_a_block_is_read_whole(self) -> None:
        block = "    steps:\n      - name: Gate\n        run: |\n          make test\n          pytest\n"
        with self.assertRaises(AssertionError):
            self.gate_targets({"test": block})
        one = "    steps:\n      - name: Gate\n        run: |\n          make test\n"
        self.assertEqual(self.gate_targets({"test": one}), ["test"])


class EveryReadyPullRequestGetsARun(unittest.TestCase):
    def setUp(self) -> None:
        self.triggers = WORKFLOW.read_text(encoding="utf-8").split("\njobs:\n")[0]

    def test_no_path_filter(self) -> None:
        self.assertNotRegex(self.triggers, r"(?m)^\s+paths(-ignore)?:")

    def test_marking_a_draft_ready_starts_a_run(self) -> None:
        self.assertRegex(self.triggers, r"types: \[[^\]]*\bready_for_review\b")

    def test_main_runs_every_night_off_the_hour(self) -> None:
        cron = re.search(r'^    - cron: "(\d+) (\d+) \* \* \*"$', self.triggers, flags=re.MULTILINE)
        assert cron is not None, "ci.yml needs a nightly schedule"
        self.assertNotEqual(cron.group(1), "0")


class _Null:
    """GitHub's `null`: what a missing property reads as, at any depth."""

    def __getattr__(self, name: str) -> _Null:
        return self

    def __bool__(self) -> bool:
        return False

    def __str__(self) -> str:
        return ""


class _Context:
    def __init__(self, values: dict) -> None:
        self.values = values

    def __getattr__(self, name: str) -> object:
        value = self.values.get(name, _Null())
        return _Context(value) if isinstance(value, dict) else value


def group(text: str, github: dict) -> str:
    """The concurrency group ci.yml gives a run with this `github` context.

    The expressions are read as Python: `&&`, `||` and `!` return what
    GitHub's do (an operand, an operand, a bool), and a missing property is
    falsy and equal to nothing, as GitHub's `null` is. Each value is then
    written into the group as GitHub writes it: `null` as `''`, a bool as
    `true` or `false`."""
    line = re.search(r"^concurrency:\n  group: (.+)$", text, flags=re.MULTILINE)
    assert line is not None, "ci.yml has no top-level `concurrency: group:`"

    def evaluate(match: re.Match[str]) -> str:
        python = match.group(1).replace("&&", " and ").replace("||", " or ")
        python = re.sub(r"!(?!=)", " not ", python)
        names = {"github": _Context(github), "format": lambda f, *args: f.format(*args)}
        value = eval(python, {"__builtins__": {}}, names)
        return str(value).lower() if isinstance(value, bool) else str(value)

    return re.sub(r"\$\{\{(.+?)\}\}", evaluate, line.group(1))


class ReadyAfterAPushStillGetsARun(unittest.TestCase):
    """A push and a `ready_for_review` close together both start a run. The
    draft one checks nothing, so it must never be the one left standing."""

    def setUp(self) -> None:
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def run_of(self, event: str, run_id: int, draft: bool | None = None, sha: str = "a1") -> str:
        github: dict = {"workflow": "CI", "event_name": event, "sha": sha, "run_id": run_id}
        if draft is None:
            github["ref"] = "refs/heads/main"
        else:
            github["ref"] = "refs/pull/7/merge"
            github["event"] = {"pull_request": {"draft": draft}}
        return group(self.text, github)

    def test_a_drafts_run_shares_a_group_with_no_other_run(self) -> None:
        draft = self.run_of("pull_request", 1, draft=True)
        others = {
            self.run_of("pull_request", 2, draft=True),
            self.run_of("pull_request", 3, draft=False),
            self.run_of("pull_request", 4, draft=False, sha="b2"),
            self.run_of("push", 5),
            self.run_of("schedule", 6),
        }
        self.assertNotIn(draft, others)

    def test_a_ready_pull_requests_runs_share_one_group(self) -> None:
        # So a newer push cancels the run of the head it replaced.
        self.assertEqual(
            self.run_of("pull_request", 1, draft=False),
            self.run_of("pull_request", 2, draft=False, sha="b2"),
        )

    def test_each_push_to_main_has_a_group_of_its_own(self) -> None:
        self.assertNotEqual(self.run_of("push", 1), self.run_of("push", 2, sha="b2"))

    def test_the_reading_tells_the_groups_apart(self) -> None:
        # The evaluator itself: the expression before the draft's group, under
        # which a late draft run could cancel the ready one.
        before = (
            "concurrency:\n  group: ${{ github.workflow }}-"
            "${{ github.event_name == 'push' && github.sha || github.ref }}\n"
        )
        context = {"workflow": "CI", "event_name": "pull_request", "ref": "refs/pull/7/merge"}
        draft = {**context, "event": {"pull_request": {"draft": True}}}
        self.assertEqual(group(before, draft), group(before, context))
        self.assertEqual(group(self.text, context), "CI-refs/pull/7/merge")

    def test_null_and_bools_are_written_as_github_writes_them(self) -> None:
        # A group ending on a missing property is one group, `CI-`, for every run.
        line = (
            "concurrency:\n  group: ${{ github.workflow }}-${{ github.nothing }}-${{ !github.x }}\n"
        )
        self.assertEqual(group(line, {"workflow": "CI"}), "CI--true")


if __name__ == "__main__":
    unittest.main()
