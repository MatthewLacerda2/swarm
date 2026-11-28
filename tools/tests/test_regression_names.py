"""`tools/regression_names.py`: which tests a change adds or changes, by name."""

from __future__ import annotations

import unittest
from pathlib import Path

from tools.regression_names import Chosen, changed_tests
from tools.regression_runners import Target, command

PYTEST = """import pytest

def helper():
    return 1

@pytest.mark.parametrize("x", [1, 2])
def test_cases(x):
    assert x

class TestGroup:
    def test_one(self):
        assert helper()

    class TestInner:
        def test_two(self):
            assert True

class Helpers:
    def test_not_collected(self):
        pass

class TestBuilt:
    def __init__(self):
        pass

    def test_not_collected_either(self):
        pass
"""
UNITTEST = """import unittest

class FakeRemote:
    def test_connection(self):
        return True

class Base(unittest.TestCase):
    def test_inherited(self):
        pass

class Mixin:
    def test_mixed(self):
        pass

class Case(Mixin, Base):
    def test_own(self):
        pass
"""
WHOLE = "no test the change adds or changes is found, only code around them"


def edit(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


class PythonTests(unittest.TestCase):
    def test_pytest_names_node_ids_one_per_parametrized_test(self) -> None:
        head = edit(edit(PYTEST, "[1, 2]", "[1, 2, 3]"), "assert True", "assert 1")
        self.assertEqual(
            changed_tests("pytest", "tests/t.py", head, PYTEST),
            Chosen(("tests/t.py::TestGroup::TestInner::test_two", "tests/t.py::test_cases"), ""),
        )

    def test_a_changed_helper_beside_a_changed_test_is_not_judged(self) -> None:
        head = edit(edit(PYTEST, "return 1", "return 2"), "assert helper()", "assert helper() == 2")
        self.assertEqual(
            changed_tests("pytest", "t.py", head, PYTEST).tests, ("t.py::TestGroup::test_one",)
        )

    def test_dropping_a_decorator_changes_its_test(self) -> None:
        base = edit(
            PYTEST, "    def test_one", "    @pytest.mark.xfail(reason='bug')\n    def test_one"
        )
        self.assertEqual(
            changed_tests("pytest", "t.py", PYTEST, base).tests, ("t.py::TestGroup::test_one",)
        )

    def test_renaming_or_reindenting_a_class_changes_none_of_its_tests(self) -> None:
        head = PYTEST.replace("class TestGroup:", "class TestRenamed:")
        head = head.replace(
            "    class TestInner:\n        def test_two(self):\n            assert True",
            "class TestInner:\n    def test_two(self):\n        assert True",
        )
        self.assertEqual(changed_tests("pytest", "t.py", head, PYTEST), Chosen((), WHOLE))

    def test_only_a_helper_changed_judges_the_whole_file(self) -> None:
        # Classes pytest does not collect (no `Test*`, or an `__init__`) are helpers too.
        head = PYTEST.replace("pass", "return").replace("return 1", "return 2")
        self.assertEqual(changed_tests("pytest", "t.py", head, PYTEST), Chosen((), WHOLE))

    def test_a_new_file_changes_every_test(self) -> None:
        self.assertEqual(len(changed_tests("pytest", "t.py", PYTEST, None).tests), 3)

    def test_unittest_names_methods_by_qualified_name(self) -> None:
        names = changed_tests("unittest", "t.py", UNITTEST, None).tests
        self.assertEqual(names, ("Base.test_inherited", "Case.test_own", "Mixin.test_mixed"))

    def test_a_class_nothing_runs_holds_no_unittest_test(self) -> None:
        head = edit(UNITTEST, "return True", "return False")
        self.assertEqual(changed_tests("unittest", "t.py", head, UNITTEST), Chosen((), WHOLE))

    def test_a_file_that_does_not_parse_is_judged_whole(self) -> None:
        why = changed_tests("unittest", "t.py", "def test_(:\n", UNITTEST).why
        self.assertEqual(why, "the head's version of the file cannot be read for its tests")
        self.assertIn("base's version", changed_tests("unittest", "t.py", UNITTEST, "(").why)


class SharedNames(unittest.TestCase):
    def test_a_name_two_tests_share_is_not_judged(self) -> None:
        # pytest would run the later one under the name both have.
        base = "def test_a():\n    assert 1\n"
        head = base + "\ndef test_a():\n    assert 2\n"
        chosen = changed_tests("pytest", "t.py", head, base)
        self.assertEqual(chosen.tests, ())
        self.assertIn("lines 4-5 have no name of their own", chosen.why)

    def test_one_shared_beside_one_alone_judges_the_one_alone(self) -> None:
        base = "def test_a():\n    assert 1\n"
        head = base + "\ndef test_a():\n    assert 2\n\ndef test_b():\n    assert 3\n"
        chosen = changed_tests("pytest", "t.py", head, base)
        self.assertEqual(chosen.tests, ("t.py::test_b",))
        self.assertIn("not judged: the changed tests at lines 4-5", chosen.why)


class TheCommand(unittest.TestCase):
    def test_each_runner_runs_only_the_named_tests(self) -> None:
        pytest = Target("pytest", "tests/t.py", ("tests/t.py::test_a",))
        self.assertIn("tests/t.py::test_a", command(pytest, Path("r"), "uv"))
        self.assertNotIn("tests/t.py", command(pytest, Path("r"), "uv"))
        unit = Target("unittest", "tools/tests/test_x.py", ("A.test_b",))
        self.assertEqual(command(unit, Path("r"), "uv")[-1], "A.test_b")

    def test_with_no_names_the_whole_file_runs(self) -> None:
        unit = command(Target("unittest", "tools/tests/test_x.py"), Path("r"), "uv")
        self.assertEqual(unit[-2:], ["tools/tests/test_x.py", "r"])


if __name__ == "__main__":
    unittest.main()
