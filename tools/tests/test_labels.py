"""`make labels` runs to its end: GitHub refuses a label whose description is
over its limit, and the recipe stops at the first refusal, so every label
after it is never made."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[2] / "Makefile"
# GitHub's limit on a label's description, in characters.
LIMIT = 100
LABEL = re.compile(r'^\tgh label create (\S+) .*--description "((?:[^"\\]|\\.)*)"', re.MULTILINE)


def recipe(makefile: str) -> str:
    """The `labels` target's recipe."""
    return makefile.split("\nlabels:\n", 1)[1].split("\n\n", 1)[0]


def labels(makefile: str) -> dict[str, str]:
    """Each label `make labels` creates, and its description as `gh` gets it
    (the shell drops the backslash before an escaped character)."""
    found = LABEL.findall(recipe(makefile))
    return {name: re.sub(r"\\(.)", r"\1", said) for name, said in found}


class Labels(unittest.TestCase):
    def test_every_description_fits_githubs_limit(self) -> None:
        found = labels(MAKEFILE.read_text(encoding="utf-8"))
        self.assertLessEqual({"architecture", "sonnet"}, found.keys())
        for name, description in found.items():
            with self.subTest(name):
                self.assertLessEqual(
                    len(description),
                    LIMIT,
                    f"shorten the `{name}` label's description in the Makefile: GitHub refuses"
                    f" more than {LIMIT} characters, and `make labels` stops there.",
                )

    def test_every_label_the_recipe_makes_is_read(self) -> None:
        makefile = MAKEFILE.read_text(encoding="utf-8")
        self.assertEqual(len(labels(makefile)), recipe(makefile).count("gh label create "))

    def test_a_description_over_the_limit_is_seen(self) -> None:
        long = "x" * (LIMIT + 1)
        makefile = f'labels:\n\tgh label create big --force --description "{long}"\n'
        self.assertEqual(labels(f"\n{makefile}"), {"big": long})
        escaped = '\nlabels:\n\tgh label create q --force --description "a \\`b\\` c"\n'
        self.assertEqual(labels(escaped), {"q": "a `b` c"})


if __name__ == "__main__":
    unittest.main()
