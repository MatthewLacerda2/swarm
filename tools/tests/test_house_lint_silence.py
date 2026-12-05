"""`tools/house_lint.py`'s ``silence`` rule: a type-checker silence names its
rule and says why the checker is wrong."""

from __future__ import annotations

import unittest
from pathlib import Path

from tools import house_lint

PATH = Path("taskswarm/x.py")
CALL = "f(fake)  "


def silences(source: str) -> list[str]:
    return [
        v
        for v in house_lint.check_source(PATH, source)
        if house_lint.SILENCE_FORM in v or house_lint.SILENCE_REASON in v
    ]


class Silences(unittest.TestCase):
    def test_a_named_rule_with_a_reason_passes(self) -> None:
        for source in (
            f"{CALL}# ty: ignore[invalid-argument-type]  a fake stands in for GitHub\n",
            f"{CALL}# ty: ignore[invalid-argument-type] - a fake stands in\n",
            f"# a fake stands in for GitHub\n{CALL}# ty: ignore[invalid-argument-type]\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(silences(source), [])

    def test_a_silence_without_a_reason_fails_and_says_what_to_do(self) -> None:
        for source in (
            f"{CALL}# ty: ignore[invalid-argument-type]\n",
            f"{CALL}# ty: ignore[invalid-argument-type] --\n",
            f"x = 1\n{CALL}# ty: ignore[invalid-argument-type]\n",
        ):
            with self.subTest(source=source):
                (only,) = silences(source)
                self.assertIn("a silence without a reason", only)
                self.assertIn("fix the code instead", only)

    def test_a_silence_above_is_not_a_reason_for_the_next(self) -> None:
        source = f"{CALL}# ty: ignore[invalid-argument-type]  a reason\n{CALL}# ty: ignore[x]\n"
        self.assertEqual([v.split(": ")[0] for v in silences(source)], [f"{PATH}:2"])

    def test_a_silence_must_name_its_rule(self) -> None:
        for source in (f"{CALL}# ty: ignore  a reason\n", f"{CALL}# ty: ignore[]  a reason\n"):
            with self.subTest(source=source):
                (only,) = silences(source)
                self.assertIn("names the rule", only)

    def test_type_ignore_is_refused_in_any_form(self) -> None:
        for comment in ("type: ignore", "type: ignore[arg-type]  a reason", "type:ignore"):
            with self.subTest(comment=comment):
                (only,) = silences(f"{CALL}# {comment}\n")
                self.assertIn("ty: ignore[<rule>]", only)

    def test_strings_and_other_comments_pass(self) -> None:
        source = 'X = "# ty: ignore"\n# the type checker ignores nothing here\n'
        self.assertEqual(silences(source), [])

    def test_tests_are_held_to_it_too(self) -> None:
        found = house_lint.check_source(Path("tests/test_x.py"), f"{CALL}# type: ignore\n")
        self.assertEqual(len(found), 1)


if __name__ == "__main__":
    unittest.main()
