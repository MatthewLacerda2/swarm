"""`tools/house_lint.py`: what each rule flags, what it lets pass, and how lines are counted."""

from __future__ import annotations

import ast
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from tools import house_lint

APP = Path("taskswarm/x.py")
TEST = Path("tests/test_x.py")


def lines_of(n: int) -> str:
    return "\n".join(f"x{i} = {i}" for i in range(n)) + "\n"


def code_file(code_lines: int) -> str:
    """A file of exactly ``code_lines`` lines of code, padded with what does not count."""
    header = '"""Module docstring\n\nspanning lines.\n"""\n'
    body = "\n".join(f"# comment {i}\n\nx{i} = {i}" for i in range(code_lines))
    return header + body + "\n"


def a_test_function(code_lines: int) -> str:
    """A test of ``code_lines`` lines of code (its ``def`` included), padded likewise."""
    lines = ["def test_big():", '    """Doc."""']
    lines += [f"    # step {i}\n\n    a{i} = {i}" for i in range(code_lines - 1)]
    return "\n".join(lines) + "\n"


def a_test_method(code_lines: int) -> str:
    lines = ["import unittest", "", "class T(unittest.TestCase):", "    def test_big(self):"]
    lines += [f"        a{i} = {i}" for i in range(code_lines - 1)]
    return "\n".join(lines) + "\n"


class FileLength(unittest.TestCase):
    def test_a_file_over_the_limit_fails_and_says_what_to_do(self) -> None:
        over = house_lint.MAX_FILE_LINES + 1
        violations = house_lint.check_source(APP, lines_of(over))
        self.assertEqual(len(violations), 1)
        self.assertIn(f"{APP}: file has {over} lines of code (max 350)", violations[0])
        self.assertIn("split it into modules", violations[0])
        self.assertIn(house_lint.DATA_FILE_MARKER, violations[0])

    def test_a_file_at_the_limit_passes(self) -> None:
        self.assertEqual(house_lint.check_source(APP, lines_of(house_lint.MAX_FILE_LINES)), [])

    def test_the_marker_in_a_docstring_excuses_nothing(self) -> None:
        source = f'"""A file that names {house_lint.DATA_FILE_MARKER} in its docstring."""\n'
        source += lines_of(house_lint.MAX_FILE_LINES + 1)
        self.assertEqual(len(house_lint.check_source(APP, source)), 1)

    def test_the_marker_inside_another_comment_excuses_nothing(self) -> None:
        source = f"# see {house_lint.DATA_FILE_MARKER}\n{lines_of(house_lint.MAX_FILE_LINES + 1)}"
        self.assertEqual(len(house_lint.check_source(APP, source)), 1)

    def test_the_house_lint_does_not_excuse_itself(self) -> None:
        own = (house_lint.REPO / "tools" / "house_lint.py").read_text(encoding="utf-8")
        self.assertIn(house_lint.DATA_FILE_MARKER, own)
        self.assertFalse(house_lint._is_data_file(house_lint._comments(own)))

    def test_the_data_file_marker_excuses_a_file(self) -> None:
        source = f"{house_lint.DATA_FILE_MARKER}\n{lines_of(house_lint.MAX_FILE_LINES + 5)}"
        self.assertEqual(house_lint.check_source(APP, source), [])

    def test_the_marker_counts_only_near_the_top(self) -> None:
        source = (
            f"{lines_of(20)}{house_lint.DATA_FILE_MARKER}\n{lines_of(house_lint.MAX_FILE_LINES)}"
        )
        self.assertNotEqual(house_lint.check_source(APP, source), [])

    def test_files_under_tests_are_exempt(self) -> None:
        for path in (TEST, Path("tools/tests/test_x.py")):
            self.assertEqual(house_lint.check_source(path, lines_of(400)), [], path)

    def test_comments_blank_lines_and_docstrings_do_not_count(self) -> None:
        at_cap = code_file(house_lint.MAX_FILE_LINES)
        self.assertGreater(len(at_cap.splitlines()), house_lint.MAX_FILE_LINES)
        self.assertEqual(house_lint.check_source(APP, at_cap), [])
        over = code_file(house_lint.MAX_FILE_LINES + 1)
        self.assertNotEqual(house_lint.check_source(APP, over), [])

    def test_a_long_string_that_is_not_a_docstring_counts(self) -> None:
        body = "\n".join(f"line {i}" for i in range(house_lint.MAX_FILE_LINES + 5))
        source = f'x = 1\nTEXT = """\n{body}\n"""\n'
        self.assertNotEqual(house_lint.check_source(APP, source), [])


class TestLength(unittest.TestCase):
    def test_a_long_test_function_fails_and_says_what_to_do(self) -> None:
        violations = house_lint.check_source(TEST, a_test_function(house_lint.MAX_TEST_LINES + 1))
        self.assertEqual(len(violations), 1)
        self.assertIn(f"{TEST}:1: test 'test_big' is 51 lines of code (max 50)", violations[0])
        self.assertIn("split it into tests", violations[0])

    def test_a_test_at_the_limit_passes(self) -> None:
        source = a_test_function(house_lint.MAX_TEST_LINES)
        self.assertEqual(house_lint.check_source(TEST, source), [])

    def test_a_test_method_in_a_class_counts_the_same(self) -> None:
        over = house_lint.check_source(TEST, a_test_method(house_lint.MAX_TEST_LINES + 1))
        self.assertTrue(any("test 'test_big'" in v for v in over))
        self.assertEqual(
            house_lint.check_source(TEST, a_test_method(house_lint.MAX_TEST_LINES)), []
        )

    def test_async_tests_count_too(self) -> None:
        source = a_test_function(house_lint.MAX_TEST_LINES + 1).replace("def ", "async def ", 1)
        self.assertNotEqual(house_lint.check_source(TEST, source), [])

    def test_only_tests_under_tests_count(self) -> None:
        source = a_test_function(house_lint.MAX_TEST_LINES + 1)
        self.assertEqual(house_lint.check_source(APP, source), [])

    def test_a_helper_in_a_test_file_is_not_a_test(self) -> None:
        source = a_test_function(house_lint.MAX_TEST_LINES + 1).replace("test_big", "helper")
        self.assertEqual(house_lint.check_source(TEST, source), [])


class CountingLines(unittest.TestCase):
    def test_a_one_line_def_with_its_docstring_counts_its_def(self) -> None:
        source = 'def f(): """doc"""\n'
        self.assertEqual(house_lint.code_lines(source, ast.parse(source)), {1})

    def test_non_ascii_docstrings_are_still_found(self) -> None:
        # ast counts columns in UTF-8 bytes, tokenize in characters: `é` is 2 bytes.
        source = (
            'def café(): """doc\ncontinued."""\n\ndef g():\n    """Résumé é."""\n    return 1\n'
        )
        self.assertEqual(house_lint.code_lines(source, ast.parse(source)), {1, 4, 6})

    def test_a_string_under_an_attribute_still_counts(self) -> None:
        source = 'class C:\n    """Doc."""\n\n    x = 1\n    """Not a docstring."""\n'
        self.assertEqual(house_lint.code_lines(source, ast.parse(source)), {1, 4, 5})

    def test_a_syntax_error_is_the_one_finding(self) -> None:
        violations = house_lint.check_source(Path("taskswarm/broken.py"), "def f(:\n")
        self.assertEqual(len(violations), 1)
        self.assertIn("syntax error", violations[0])


class Scanning(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_main(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = house_lint.main(list(argv))
        return code, out.getvalue()

    def test_main_reports_every_finding_and_fails(self) -> None:
        (self.root / "tests").mkdir()
        (self.root / "tests/test_x.py").write_text("def test_ok():\n    assert True\n")
        self.assertEqual(self.run_main(str(self.root)), (0, "house_lint: clean\n"))
        (self.root / "tests/test_x.py").write_text(a_test_function(house_lint.MAX_TEST_LINES + 1))
        (self.root / "big.py").write_text(lines_of(house_lint.MAX_FILE_LINES + 1))
        code, out = self.run_main(str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("test 'test_big'", out)
        self.assertIn(f"big.py: file has {house_lint.MAX_FILE_LINES + 1} lines", out)
        self.assertIn("house_lint: 2 finding(s)", out)

    def test_a_tests_folder_above_the_tree_exempts_nothing(self) -> None:
        root = self.root / "tests" / "repo"
        root.mkdir(parents=True)
        (root / "big.py").write_text(lines_of(house_lint.MAX_FILE_LINES + 1))
        self.assertTrue(any("big.py: file has" in v for v in house_lint.scan(root)))

    def test_tests_are_exempt_from_file_length_in_a_scan_of_the_whole_tree(self) -> None:
        for folder in ("tests", "tools/tests"):
            (self.root / folder).mkdir(parents=True)
            (self.root / folder / "test_big.py").write_text(lines_of(400))
        self.assertEqual(house_lint.scan(self.root), [])

    def test_a_scan_of_the_tests_folder_itself_judges_them_as_tests(self) -> None:
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_big.py").write_text(lines_of(400))
        self.assertEqual(house_lint.scan(tests), [])
        (tests / "test_long.py").write_text(a_test_function(house_lint.MAX_TEST_LINES + 1))
        self.assertEqual(len(house_lint.scan(tests)), 1)

    def test_the_repositorys_tests_are_never_held_to_the_file_length(self) -> None:
        findings = house_lint.scan(house_lint.REPO)
        self.assertEqual([f for f in findings if "/tests/" in f and "file has" in f], [])

    def test_a_missing_or_empty_root_fails(self) -> None:
        for root in (self.root / "missing", self.root):
            self.assertEqual(self.run_main(str(root))[0], 1, root)

    def test_caches_and_virtualenvs_are_skipped(self) -> None:
        (self.root / "ok.py").write_text("x = 1\n")
        for skipped in (".venv/lib", "__pycache__"):
            (self.root / skipped).mkdir(parents=True)
            (self.root / skipped / "big.py").write_text(lines_of(house_lint.MAX_FILE_LINES + 1))
        self.assertEqual(house_lint.scan(self.root), [])

    def test_the_repository_is_the_default_root(self) -> None:
        files = house_lint.iter_python_files(house_lint.REPO)
        self.assertIn(house_lint.REPO / "tools" / "house_lint.py", files)


if __name__ == "__main__":
    unittest.main()
