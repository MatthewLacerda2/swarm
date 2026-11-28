"""`tools/house_lint.py`'s ``marker`` rule: no comment promising work for later."""

from __future__ import annotations

import unittest
from pathlib import Path

from tools import house_lint

PATH = Path("taskswarm/x.py")


def markers(source: str) -> list[str]:
    return [v for v in house_lint.check_source(PATH, source) if "comment:" in v]


class Markers(unittest.TestCase):
    def test_each_marker_in_a_comment_fails_and_says_what_to_do(self) -> None:
        for marker in house_lint.MARKERS:
            with self.subTest(marker=marker):
                self.assertEqual(
                    markers(f"x = 1  # {marker}: tidy this\n"),
                    [f"{PATH}:1: '{marker}' comment: {house_lint.MARKER_ADVICE}"],
                )
        self.assertIn("open an issue", house_lint.MARKER_ADVICE)

    def test_a_word_that_only_contains_a_marker_passes(self) -> None:
        for word in ("todos", "TODO_LIST", "MYTODO", "_HACK", "hacker", "XXXL", "todo", "Fixme"):
            with self.subTest(word=word):
                self.assertEqual(markers(f"# {word}\n"), [])

    def test_markers_in_strings_and_docstrings_pass(self) -> None:
        source = '"""TODO in a docstring."""\n\nWORDS = ("TODO", "FIXME")\nNOTE = f"HACK {1}"\n'
        self.assertEqual(markers(source), [])

    def test_an_allow_on_the_line_or_directly_above_passes(self) -> None:
        self.assertEqual(
            markers("# TODO is the format  lint: allow(marker) it names the word\n"), []
        )
        self.assertEqual(
            markers("# lint: allow(marker) `TODO` is quoted below\n# - TODO: ...\n"), []
        )

    def test_an_allow_excuses_only_the_line_below_it(self) -> None:
        source = "# lint: allow(marker) a reason\n# TODO\n# XXX\nx = 1  # FIXME\n"
        self.assertEqual([v.split(": '")[0] for v in markers(source)], [f"{PATH}:3", f"{PATH}:4"])

    def test_an_allow_needs_a_reason(self) -> None:
        for source in (
            "# TODO  lint: allow(marker)\n",
            "# TODO  lint: allow(marker) -- \n",
            "# TODO  lint: allow(marker): —\n",
            "# lint: allow(marker) # FIXME\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(len(markers(source)), 1)
        self.assertEqual(markers("# TODO  lint: allow(marker): — the format\n"), [])

    def test_an_allow_for_another_rule_or_in_a_string_does_not_excuse(self) -> None:
        self.assertEqual(len(markers("# FIXME  lint: allow(other) a reason\n")), 1)
        self.assertEqual(len(markers('x = "lint: allow(marker) a reason"  # FIXME\n')), 1)
        self.assertEqual(len(markers('NOTE = "lint: allow(marker) a reason"\n# FIXME\n')), 1)

    def test_tests_are_held_to_it_too(self) -> None:
        self.assertEqual(len(house_lint.check_source(Path("tests/test_x.py"), "# TODO\n")), 1)


if __name__ == "__main__":
    unittest.main()
