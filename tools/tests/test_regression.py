"""`tools/regression.py`'s decisions: what is owed, what runs, how it is judged."""

from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from tools import regression_github
from tools.regression import laid, owed, target, targets, verdict
from tools.regression_owed import excused, fixes, reading
from tools.regression_runners import (
    BROKEN,
    FAILED,
    PASSED,
    Target,
    command,
    pytest_outcome,
    unittest_outcome,
)

FIX = {"labels": [{"name": "fix"}]}
FEAT = {"labels": [{"name": "feat"}]}
REASON = "No regression test on base: the bug only shows against the real API."
PYTEST = Target("pytest", "tests/test_store.py")


def junit(*messages: str) -> str:
    cases = "".join(f'<testcase name="t"><failure message="{m}"/></testcase>' for m in messages)
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>"


class WhatIsOwed(unittest.TestCase):
    def test_the_reading_names_the_fixes_and_whether_they_are_excused(self) -> None:
        # The job records it and the queue compares it: any change in what is
        # owed must change the text.
        self.assertEqual(reading([], REASON), "it closes no `fix` issue")
        self.assertEqual(reading([3, 12], "Closes #3"), "it closes #3, #12, labelled `fix`")
        self.assertEqual(reading([3], REASON), "it closes #3, labelled `fix`; excused")

    def test_only_an_issue_labelled_fix_owes_a_test(self) -> None:
        issues = {1: FIX, 2: FEAT, 3: {**FIX, "pull_request": {}}}
        self.assertEqual(fixes(issues), [1])

    def test_a_fix_with_no_test_file_is_refused(self) -> None:
        self.assertTrue(owed([1], "Closes #1", []))
        self.assertEqual(owed([1], "Closes #1", [PYTEST]), [])
        self.assertEqual(owed([], "Closes #1", []), [])

    def test_an_exception_line_with_its_reason_owes_nothing(self) -> None:
        self.assertEqual(owed([1], f"Closes #1\n\n{REASON}\n", []), [])
        self.assertEqual(excused(f"- **{REASON}**"), "the bug only shows against the real API.")

    def test_an_exception_needs_a_reason_and_a_line_of_its_own(self) -> None:
        self.assertIsNone(excused("No regression test on base: n/a"))
        self.assertIsNone(excused(f"See: {REASON}"))


class AsAScript(unittest.TestCase):
    def test_it_imports_as_the_makefile_runs_it(self) -> None:
        # `make regression-plan` runs it as a script, whose own folder is the
        # path: what it imports from the queue (`closing.py`) must import there.
        script = Path(__file__).resolve().parents[1] / "regression.py"
        done = subprocess.run((sys.executable, script, "--help"), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)


class WhatRuns(unittest.TestCase):
    def test_each_folder_names_its_runner(self) -> None:
        self.assertEqual(target("tests/test_plan.py"), Target("pytest", "tests/test_plan.py"))
        self.assertEqual(
            target("tools/tests/test_comments.py"),
            Target("unittest", "tools/tests/test_comments.py"),
        )

    def test_helpers_and_other_folders_name_no_target(self) -> None:
        for path in (
            "tests/conftest.py",
            "taskswarm/test_x.py",
            "connectors/test_x.py",
            "tests/test_x.txt",
            "tools/regression.py",
        ):
            self.assertIsNone(target(path), path)

    def test_helpers_and_fixtures_are_laid_over_too(self) -> None:
        for path in ("tests/conftest.py", "tools/tests/fixtures/human_checks.json"):
            self.assertTrue(laid(path), path)
        self.assertFalse(laid("taskswarm/store.py"))

    def test_a_deleted_test_runs_nothing(self) -> None:
        paths = ["tests/test_gone.py", "tests/test_kept.py"]
        found = targets(paths, lambda p: p.endswith("kept.py"))
        self.assertEqual(found, [Target("pytest", "tests/test_kept.py")])

    def test_the_projects_tests_run_with_uv_on_the_bases_lockfile(self) -> None:
        argv = command(PYTEST._replace(tests=("tests/test_store.py::test_a",)), Path("r"), "uv")
        self.assertEqual(argv[:4], ["uv", "run", "--frozen", "pytest"])
        self.assertIn("tests/test_store.py::test_a", argv)
        self.assertNotIn("tests/test_store.py", argv)
        self.assertIn("--junitxml=r", argv)
        self.assertIn("tests/test_store.py", command(PYTEST, Path("r"), "uv"))


class HowItIsJudged(unittest.TestCase):
    def test_a_failure_on_the_base_passes_the_check(self) -> None:
        self.assertEqual(pytest_outcome(1, junit("assert 1 == 2")), FAILED)
        self.assertEqual(verdict({PYTEST: FAILED, PYTEST._replace(path="b"): PASSED}), [])

    def test_a_pass_on_the_base_is_refused(self) -> None:
        ran = (
            '<testsuites><testcase name="t"/><testcase name="u"><skipped/></testcase></testsuites>'
        )
        self.assertEqual(pytest_outcome(0, ran), PASSED)
        self.assertIn("passes on the base", "\n".join(verdict({PYTEST: PASSED})))

    def test_only_a_missing_name_does_not_count(self) -> None:
        missing = (
            "ImportError: x",
            "NameError: name 'f' is not defined",
            "AttributeError: module 'core' has no attribute 'f'",
        )
        self.assertEqual(pytest_outcome(1, junit(*missing)), BROKEN)
        self.assertEqual(pytest_outcome(1, junit(*missing, "assert 0")), FAILED)
        self.assertTrue(verdict({PYTEST: BROKEN}))

    def test_a_signature_the_base_lacks_does_not_count(self) -> None:
        # Calling the fix's new parameter fails on any base.
        for message in (
            "TypeError: decide() got an unexpected keyword argument 'strict'",
            "TypeError: f() takes 1 positional argument but 2 were given",
            "TypeError: f() takes from 1 to 2 positional arguments but 3 were given",
            "TypeError: f() missing 1 required positional argument: 'x'",
        ):
            self.assertEqual(pytest_outcome(1, junit(message)), BROKEN, message)
        other = "TypeError: unsupported operand type(s) for +: 'int' and 'str'"
        self.assertEqual(pytest_outcome(1, junit(other)), FAILED)

    def test_an_attribute_error_on_none_is_the_bug(self) -> None:
        none = "AttributeError: 'NoneType' object has no attribute 'id'"
        self.assertEqual(pytest_outcome(1, junit(none)), FAILED)

    def test_a_file_that_does_not_import_or_set_up_does_not_count(self) -> None:
        self.assertEqual(pytest_outcome(2, ""), BROKEN)
        errored = '<testsuites><testcase name="t"><error message="no db"/></testcase></testsuites>'
        self.assertEqual(pytest_outcome(1, errored), BROKEN)

    def test_unittest_reports_what_failed(self) -> None:
        report = json.dumps({"loaded": True, "failures": ["AssertionError: 1 != 2"]})
        self.assertEqual(unittest_outcome(1, report), FAILED)
        self.assertEqual(unittest_outcome(1, json.dumps({"loaded": False, "failures": []})), BROKEN)

    def test_a_run_whose_every_test_is_skipped_cannot_be_judged(self) -> None:
        skipped = '<testsuites><testcase name="t"><skipped/></testcase></testsuites>'
        self.assertEqual(pytest_outcome(0, skipped), BROKEN)
        self.assertEqual(pytest_outcome(0, ""), BROKEN)
        self.assertEqual(pytest_outcome(1, "<testsuites><testcase"), BROKEN)  # cut short
        report = {"loaded": True, "failures": []}
        self.assertEqual(unittest_outcome(0, json.dumps({**report, "ran": 0})), BROKEN)
        self.assertEqual(unittest_outcome(0, json.dumps({**report, "ran": 1})), PASSED)
        hidden = {**report, "ran": 1, "unmatched": ["T.test_hidden"]}
        self.assertEqual(unittest_outcome(0, json.dumps(hidden)), BROKEN)

    def test_no_target_is_refused(self) -> None:
        self.assertTrue(verdict({}))


class WhatGitHubSaid(unittest.TestCase):
    """A failed `gh api` call, read from what `gh` says, as it says it."""

    def ask(self, code: int, said: str) -> None:
        done = subprocess.CompletedProcess(("gh",), code, stdout="", stderr=said)
        with mock.patch.object(regression_github.subprocess, "run", return_value=done):
            regression_github.gh("repos/o/r/issues/7")

    def test_a_number_github_does_not_have_is_a_wrong_number(self) -> None:
        for said in ("gh: Not Found (HTTP 404)", "gh: Validation Failed (HTTP 422)"):
            with self.subTest(said), self.assertRaises(LookupError):
                self.ask(1, said)

    def test_no_answer_names_its_cause_and_not_the_number(self) -> None:
        refused = (
            'Get "https://api.github.com/x": dial tcp 127.0.0.1:1: connect: connection refused'
        )
        cases = [
            (1, "gh: Bad credentials (HTTP 401)", "gh auth status"),
            (4, "To get started with GitHub CLI, please run:  gh auth login", "gh auth status"),
            (1, refused, "check the network"),
            (1, "dial tcp: lookup api.github.com: no such host", "check the network"),
            (1, "gh: Server Error (HTTP 502)", "GitHub's own error"),
            (1, "gh: API rate limit exceeded for user ID 1. (HTTP 403)", "rate limit"),
            (1, "gh: Resource not accessible by integration (HTTP 403)", "`permissions:`"),
            (1, "gh: Too Many Requests (HTTP 429)", "rate limit"),
            (1, "gh: Unavailable For Legal Reasons (HTTP 451)", "not recognised"),
            (1, "something gh has never said", "not recognised"),
        ]
        for code, said, cause in cases:
            with self.subTest(said), self.assertRaises(Exception) as raised:
                self.ask(code, said)
            self.assertNotIsInstance(raised.exception, LookupError, "blamed on the number")
            self.assertIn(cause, str(raised.exception))
            self.assertIn(said, str(raised.exception))


if __name__ == "__main__":
    unittest.main()
