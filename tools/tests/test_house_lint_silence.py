"""`tools/house_lint.py`'s ``silence`` rule: a type-checker silence names its
rule and says why the checker is wrong."""

from __future__ import annotations

import tempfile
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
            f"{CALL}# ty: ignore[invalid-argument-type]  # noqa: E501\n",
            f"{CALL}# ty: ignore[invalid-argument-type]  # lint: allow(marker) other\n",
            f"{CALL}# ty: ignore[invalid-argument-type]  fakes\n",
        ):
            with self.subTest(source=source):
                (only,) = silences(source)
                self.assertIn("a silence without a reason", only)
                self.assertIn("fix the code instead", only)

    def test_a_comment_trailing_code_above_is_that_codes_not_a_reason(self) -> None:
        (only,) = silences(f"foo()  # retry once\n{CALL}# ty: ignore[invalid-argument-type]\n")
        self.assertIn("a silence without a reason", only)

    def test_another_tools_instruction_is_not_a_reason(self) -> None:
        after = ("# fmt: skip", "# pragma: no cover", "# pyright: ignore", "# ty: ignore[other]")
        above = ("# noqa: E501", "# fmt: off", "# noqa", "# pragma: no cover")
        sources = [f"{CALL}# ty: ignore[invalid-argument-type]  {c}\n" for c in after] + [
            f"{c}\n{CALL}# ty: ignore[invalid-argument-type]\n" for c in above
        ]
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(len(silences(source)), 1, silences(source))

    def test_a_plain_reason_passes_after_or_above(self) -> None:
        for source in (
            f"{CALL}# ty: ignore[invalid-argument-type]  the fake is not a GitHub\n",
            f"# the fake is not a GitHub\n{CALL}# ty: ignore[invalid-argument-type]\n",
            f"{CALL}# ty: ignore[invalid-argument-type, missing-attribute]  a fake stands in\n",
        ):
            with self.subTest(source=source):
                self.assertEqual(silences(source), [])

    def test_a_reason_before_another_tools_pragma_passes(self) -> None:
        source = f"{CALL}# ty: ignore[invalid-argument-type]  a fake stands in  # noqa: E501\n"
        self.assertEqual(silences(source), [])

    def test_a_silence_above_is_not_a_reason_for_the_next(self) -> None:
        source = f"{CALL}# ty: ignore[invalid-argument-type]  a reason\n{CALL}# ty: ignore[x]\n"
        self.assertEqual([v.split(": ")[0] for v in silences(source)], [f"{PATH}:2"])

    def test_a_silence_must_name_its_rule(self) -> None:
        for source in (
            f"{CALL}# ty: ignore  a reason\n",
            f"{CALL}# ty: ignore[]  a reason\n",
            f"{CALL}# ty: ignore[,]  a reason\n",
        ):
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


class SilencesInSettings(unittest.TestCase):
    SETTINGS = Path("pyproject.toml")

    def test_a_rule_turned_off_fails_wherever_it_is_set(self) -> None:
        text = (
            '[tool.ty.rules]\ninvalid-argument-type = "ignore"\n'
            '[[tool.ty.overrides]]\ninclude = ["tests/**"]\n'
            '[tool.ty.overrides.rules]\nmissing-attribute = "ignore"\n'
        )
        found = house_lint.check_ty_settings(self.SETTINGS, text)
        self.assertEqual(len(found), 2, found)
        self.assertIn("`invalid-argument-type` to ignore", found[0])
        self.assertIn("override 1 of [[tool.ty.overrides]]", found[1])
        self.assertIn(house_lint.SILENCE_CONFIG, found[1])

    def test_rules_raised_or_left_alone_pass(self) -> None:
        text = '[tool.ruff]\nline-length = 100\n[tool.ty.rules]\nunused-ignore-comment = "error"\n'
        self.assertEqual(house_lint.check_ty_settings(self.SETTINGS, text), [])

    def test_a_scan_reads_the_folders_settings(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "x.py").write_text("x = 1\n")
            (root / "pyproject.toml").write_text('[tool.ty.rules]\ndeprecated = "ignore"\n')
            (only,) = house_lint.scan(root)
        self.assertIn("`deprecated` to ignore", only)

    def test_a_ty_toml_anywhere_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "x.py").write_text("x = 1\n")
            (root / "sub").mkdir()
            for name in ("ty.toml", "sub/ty.toml", "pretty.toml"):
                (root / name).write_text('[rules]\ninvalid-argument-type = "ignore"\n')
            found = house_lint.scan(root)
        self.assertEqual(
            sorted(f.split(": ")[0] for f in found),
            [str(root / "sub/ty.toml"), str(root / "ty.toml")],
        )
        self.assertIn("put ty's settings in pyproject.toml", found[0])

    def test_a_folder_with_its_settings_in_pyproject_passes(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "x.py").write_text("x = 1\n")
            (root / "pyproject.toml").write_text('[tool.ty.rules]\ndeprecated = "error"\n')
            self.assertEqual(house_lint.scan(root), [])

    def test_the_repositorys_settings_pass(self) -> None:
        settings = house_lint.REPO / "pyproject.toml"
        self.assertEqual(house_lint.check_ty_settings(settings, settings.read_text()), [])


if __name__ == "__main__":
    unittest.main()
