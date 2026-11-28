"""`tools/review_triggers.py`: which changes owe an independent review, and that
the skill's *When* names no path the list misses."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tools import review_triggers

SKILL = Path(__file__).resolve().parents[2] / ".claude/skills/independent-review/SKILL.md"


def hit(*paths: str, **more) -> list[str]:
    return [line.split(":")[0] for line in review_triggers.hits(list(paths), **more)]


def skill_paths(text: str) -> list[str]:
    """Every path the skill's *When* section names in backticks."""
    when = text.split("\n## When\n", 1)[1].split("\n## ", 1)[0]
    tokens = re.findall(r"`([^`\s]+)`", when)
    return [t for t in tokens if "/" in t or re.search(r"\.[\w-]+$", t) or t == "Makefile"]


def uncovered(paths: list[str]) -> list[str]:
    """The paths no trigger's patterns cover (a folder, by a file inside it)."""
    patterns = tuple(p for group in review_triggers.TRIGGERS.values() for p in group)
    probes = {path: f"{path}probe.py" if path.endswith("/") else path for path in paths}
    return [path for path, probe in probes.items() if not review_triggers.matches(patterns, probe)]


def unnamed(paths: list[str]) -> list[str]:
    """The trigger patterns the paths do not name: a folder pattern `a/**` is
    named as `a/`, any other pattern as itself."""
    patterns = [p for group in review_triggers.TRIGGERS.values() for p in group]
    return [p for p in patterns if p.removesuffix("**") not in paths]


class Triggers(unittest.TestCase):
    def test_each_trigger_by_its_paths(self) -> None:
        self.assertEqual(hit("taskswarm/safeio.py"), ["the sandbox and file safety"])
        self.assertEqual(hit("agent_bin/search"), ["the sandbox and file safety"])
        self.assertEqual(hit("taskswarm/store.py"), ["the gates on the plan and the store"])
        self.assertEqual(hit("taskswarm/searches.py"), ["the schedule and the money"])
        self.assertEqual(hit("taskswarm/prompts/system.md"), ["what agents are told"])
        self.assertEqual(hit(".github/rulesets/main.json", "tools/x.py"), ["CI and the gates"])
        self.assertEqual(hit("pyproject.toml"), ["CI and the gates"])

    def test_everything_else_owes_nothing(self) -> None:
        paths = ("README.md", "taskswarm/channels.py", "tests/test_store.py", "connectors/x.py")
        self.assertEqual(hit(*paths), [])

    def test_a_folder_pattern_covers_what_is_nested_in_it(self) -> None:
        self.assertEqual(hit("tools/merge_queue/repo.py"), ["CI and the gates"])
        self.assertEqual(hit(".github/workflows/ci.yml"), ["CI and the gates"])

    def test_one_line_per_trigger_naming_at_most_three_paths(self) -> None:
        found = review_triggers.hits([f"tools/{n}.py" for n in "abcde"])
        self.assertEqual(found, ["CI and the gates: tools/a.py, tools/b.py, tools/c.py (+2 more)"])

    def test_a_refactor_is_its_label_or_its_size(self) -> None:
        self.assertEqual(hit("x.py", labels=["refactor"]), ["refactor"])
        self.assertEqual(hit("x.py", additions=review_triggers.REFACTOR_LINES + 1), ["refactor"])
        self.assertEqual(hit("x.py", additions=review_triggers.REFACTOR_LINES), [])


class TheSkill(unittest.TestCase):
    """The skill is read only once it exists; until then there is nothing to compare."""

    def setUp(self) -> None:
        if not SKILL.is_file():
            self.skipTest(".claude/skills/independent-review/SKILL.md does not exist yet")
        self.text = SKILL.read_text(encoding="utf-8")

    def test_every_path_its_when_names_is_a_trigger_here(self) -> None:
        paths = skill_paths(self.text)
        self.assertTrue(paths, "the skill's *When* section names no path: is it still read?")
        self.assertEqual(uncovered(paths), [], "in the skill, but no trigger here covers them")

    def test_every_path_a_trigger_holds_is_named_in_its_when(self) -> None:
        missing = unnamed(skill_paths(self.text))
        self.assertEqual(
            missing, [], "in a trigger here, but the skill's *When* does not name them"
        )

    def test_the_skill_points_here(self) -> None:
        self.assertIn("tools/review_triggers.py", self.text)


class SkillPaths(unittest.TestCase):
    """How the skill is read, on a page made up here, so it is tested before the skill exists."""

    PAGE = (
        "# Independent review\n\n## When\n\n"
        "- **The sandbox**: `taskswarm/sandbox.py` and `agent_bin/`, in `make tools`.\n"
        "- **CI**: the `Makefile` and `.github/`.\n\n"
        "## Dispatch\n\n- `taskswarm/channels.py` is named outside *When*.\n"
    )

    def test_only_the_when_section_is_read_and_only_paths(self) -> None:
        paths = skill_paths(self.PAGE)
        self.assertEqual(paths, ["taskswarm/sandbox.py", "agent_bin/", "Makefile", ".github/"])
        self.assertEqual(uncovered(paths), [])

    def test_a_trigger_path_the_skill_leaves_out_is_named(self) -> None:
        everything = [p.removesuffix("**") for g in review_triggers.TRIGGERS.values() for p in g]
        self.assertEqual(unnamed(everything), [])
        self.assertEqual(unnamed([p for p in everything if p != "agent_bin/"]), ["agent_bin/**"])
        self.assertIn(".python-version", skill_paths("# S\n## When\n\n`.python-version`\n"))

    def test_a_path_no_trigger_covers_is_named(self) -> None:
        found = uncovered(["taskswarm/channels.py", "agent_bin/"])
        self.assertEqual(found, ["taskswarm/channels.py"])


class CommandLine(unittest.TestCase):
    def test_it_prints_the_triggers_or_says_none(self) -> None:
        self.assertEqual(review_triggers.main(["Makefile\n"]), "CI and the gates: Makefile")
        self.assertIn("no trigger", review_triggers.main(["README.md\n"]))


if __name__ == "__main__":
    unittest.main()
