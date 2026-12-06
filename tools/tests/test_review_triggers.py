"""`tools/review_triggers.py`: which changes owe an independent review, at
what level, and that the skill's *When* names no path the list misses."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools import review_triggers
from tools.merge_queue import judge, repo

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".claude/skills/independent-review/SKILL.md"
# A command piped into the tool, however the pipe is spaced or wrapped.
PIPED = re.compile(r"\|\s*python3(\.\d+)?\s+-m\s+tools\.review_triggers")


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
        self.assertEqual(hit("uv.lock"), ["CI and the gates"])

    def test_everything_else_owes_nothing(self) -> None:
        paths = ("README.md", "tests/test_store.py", "connectors/x.py", "services/x.yml")
        self.assertEqual(hit(*paths), [])

    def test_what_claude_code_enforces_owes_a_review_and_its_prose_does_not(self) -> None:
        self.assertEqual(hit(".claude/settings.json"), ["CI and the gates"])
        self.assertEqual(hit(".claude/hooks/format-python.sh"), ["CI and the gates"])
        self.assertEqual(hit(".claude/agents/coder.md", ".claude/skills/ci-merge/SKILL.md"), [])

    def test_the_agent_loop_and_the_channels_owe_a_review(self) -> None:
        self.assertEqual(hit("taskswarm/agent.py"), ["the schedule and the money"])
        self.assertEqual(hit("taskswarm/channels.py"), ["the gates on the plan and the store"])

    def test_every_file_of_the_package_is_on_a_list_or_off_on_purpose(self) -> None:
        # The run folder's README, the status report, a run's outcome line,
        # the command line, the empty package file and the example settings
        # enforce no rule: a change to them owes no review. A new module is
        # placed on a list, or here with its reason.
        off = {"readme.py", "status.py", "outcome.py", "__main__.py", "__init__.py"}
        off.add("config.local.example.toml")
        # The tool's rules in prose, like the root `CLAUDE.md`: a change to a
        # rule is the user's decision, which a review does not stand in for.
        off.add("CLAUDE.md")
        listed = subprocess.run(
            ["git", "ls-files", "taskswarm"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
        for path in listed:
            with self.subTest(path=path):
                name = path.removeprefix("taskswarm/")
                self.assertEqual(hit(path) == [], name in off, f"place {path}")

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


PYPROJECT = """\
[project]
name = "x"
requires-python = ">=3.14"
dependencies = ["anthropic>=0.80"]

[dependency-groups]
dev = ["pytest>=8", "ruff==0.17.3"]

[tool.ruff]
line-length = 100
"""


def edited(*changes: tuple[str, str]) -> str:
    text = PYPROJECT
    for old, new in changes:
        assert old in text, old
        text = text.replace(old, new)
    return text


class Pyproject(unittest.TestCase):
    """`pyproject.toml` counts only when what the gates read of it moves."""

    def test_a_version_alone_is_no_trigger_in_any_list(self) -> None:
        extra = '\n[project.optional-dependencies]\nlib = ["pyarrow>={}"]\n'
        for text in (
            edited(('"anthropic>=0.80"', '"anthropic>=0.90"')),
            edited(('"ruff==0.17.3"', '"ruff==0.18.0"'), ('"pytest>=8"', '"pytest >= 9, <10"')),
        ):
            with self.subTest(text):
                self.assertFalse(review_triggers.gated(PYPROJECT, text))
        bumped = PYPROJECT + extra.format(20), PYPROJECT + extra.format(21)
        self.assertFalse(review_triggers.gated(*bumped))

    def test_a_dependency_added_to_any_list_is_a_trigger(self) -> None:
        for text in (
            edited(('"anthropic>=0.80"', '"anthropic>=0.80", "pytest-randomly"')),
            edited(('"anthropic>=0.80"', '"anthropic>=0.80", "x @ git+https://example.com/x"')),
            edited(('"anthropic>=0.80"', '"anthropic[bedrock]>=0.80"')),
            # A new extra of the tool's, with a dependency of its own.
            PYPROJECT + '\n[project.optional-dependencies]\nlib = ["pyarrow>=20"]\n',
        ):
            with self.subTest(text):
                self.assertTrue(review_triggers.gated(PYPROJECT, text))

    def test_a_dependency_removed_from_any_list_is_no_trigger(self) -> None:
        extra = '\n[project.optional-dependencies]\nlib = ["pyarrow>=20"]\n'
        for before, after in (
            (PYPROJECT, edited(('"anthropic>=0.80"', ""))),
            (PYPROJECT, edited(('"pytest>=8", ', ""), ('"ruff==0.17.3"', '"ruff==0.18.0"'))),
            (PYPROJECT, edited(('[dependency-groups]\ndev = ["pytest>=8", "ruff==0.17.3"]\n', ""))),
            (PYPROJECT + extra, PYPROJECT),  # the tool's only extra, gone
        ):
            with self.subTest(after):
                self.assertFalse(review_triggers.gated(before, after))

    def test_a_dependency_moved_to_another_list_is_a_trigger(self) -> None:
        moved = edited(('"anthropic>=0.80"', ""), ('"pytest>=8", ', '"pytest>=8", "anthropic", '))
        self.assertTrue(review_triggers.gated(PYPROJECT, moved))
        gone_and_set = edited(('"pytest>=8", ', ""), ("line-length = 100", "line-length = 99"))
        self.assertTrue(review_triggers.gated(PYPROJECT, gone_and_set))

    def test_what_the_gates_read_is_a_trigger(self) -> None:
        for text in (
            edited(("line-length = 100", "line-length = 120")),
            edited(('">=3.14"', '">=3.15"')),
            edited(('"pytest>=8", ', '"pytest>=8", "mypy>=1", ')),
            edited(('"pytest>=8"', '"pytest[cov]>=8"')),
        ):
            with self.subTest(text):
                self.assertTrue(review_triggers.gated(PYPROJECT, text))

    def test_a_side_missing_or_unreadable_is_a_trigger(self) -> None:
        self.assertTrue(review_triggers.gated(None, PYPROJECT))
        self.assertTrue(review_triggers.gated(PYPROJECT, None))
        self.assertTrue(review_triggers.gated(PYPROJECT, "[project\n"))

    def test_judged_quiet_it_counts_for_nothing_and_unjudged_by_its_path(self) -> None:
        name = review_triggers.PYPROJECT
        self.assertEqual(hit(name, quiet=[name]), [])
        self.assertEqual(hit(name, "Makefile", quiet=[name]), ["CI and the gates"])
        self.assertEqual(hit(name), ["CI and the gates"])
        self.assertEqual(review_triggers.planned([name]), "CI and the gates: pyproject.toml")

    def test_a_workflow_is_always_one(self) -> None:
        workflows = (".github/workflows/ci.yml", ".github/actions/setup/action.yml")
        for path in workflows:
            self.assertEqual(hit(path), ["CI and the gates"], path)
            self.assertNotIn(path, review_triggers.ungated([path], lambda p: ("", "")))


# The project's entry in `uv.lock`, naming what `PYPROJECT` names.
PROJECT = """
[[package]]
name = "x"
version = "0.1.0"
source = { editable = "." }
dependencies = [{ name = "anthropic" }]

[package.dev-dependencies]
dev = [{ name = "pytest" }, { name = "ruff" }]
"""


def lock(*pins: str, project: str = PROJECT) -> str:
    """A `uv.lock` resolving each `name==version`, then the project's entry."""
    entries = []
    for pin in pins:
        name, version = pin.split("==")
        entries.append(f'[[package]]\nname = "{name}"\nversion = "{version}"\n')
    return 'version = 1\nrequires-python = ">=3.14"\n\n' + "\n".join(entries) + project


PINS = ("anthropic==2.16.0", "httpx==0.28.1", "pytest==8.4.0", "ruff==0.17.3")
LOCK = lock(*PINS)


def pinned(*changes: str, project: str = PROJECT) -> str:
    """`LOCK` with each `name==version` in `changes` in place of that package's
    pin, or added; a bare name takes the package out."""
    pins: dict[str, str] = dict(pin.partition("==")[::2] for pin in PINS)
    for change in changes:
        name, _, version = change.partition("==")
        pins[name] = version
    return lock(*(f"{n}=={v}" for n, v in pins.items() if v), project=project)


class Lock(unittest.TestCase):
    """`uv.lock` counts only when a package the project names crosses a major version."""

    def test_a_named_package_inside_its_major_version_is_no_trigger(self) -> None:
        moved = pinned("anthropic==2.17.0", "pytest==8.5.1", "ruff==0.18.0")
        self.assertFalse(review_triggers.lock_gated(LOCK, moved))
        self.assertFalse(review_triggers.lock_gated(LOCK, LOCK))

    def test_a_named_package_across_a_major_version_is_a_trigger(self) -> None:
        for change in ("anthropic==3.0.0", "pytest==9.0", "ruff==1.0.0", "anthropic==1!2.16.0"):
            with self.subTest(change):
                self.assertTrue(review_triggers.lock_gated(LOCK, pinned(change)))

    def test_a_package_the_project_does_not_name_is_no_trigger(self) -> None:
        self.assertFalse(review_triggers.lock_gated(LOCK, pinned("httpx==1.0.0")))

    def test_a_package_removed_is_no_trigger_and_one_added_is(self) -> None:
        without = PROJECT.replace('{ name = "pytest" }, ', "")
        self.assertFalse(review_triggers.lock_gated(LOCK, pinned("pytest", project=without)))
        named = PROJECT.replace(
            '[{ name = "anthropic" }]', '[{ name = "anthropic" }, { name = "a" }]'
        )
        self.assertTrue(review_triggers.lock_gated(LOCK, pinned("a==1.0", project=named)))

    def test_every_resolution_of_a_forked_package_counts(self) -> None:
        forked = LOCK + '\n[[package]]\nname = "anthropic"\nversion = "1.9.0"\n'
        self.assertFalse(review_triggers.lock_gated(forked, LOCK))
        self.assertTrue(review_triggers.lock_gated(forked, forked.replace('"1.9.0"', '"3.0.0"')))

    def test_a_virtual_project_names_its_packages_and_no_project_names_all(self) -> None:
        virtual = PROJECT.replace("editable", "virtual")
        quiet = pinned("httpx==1.0.0", project=virtual)
        self.assertFalse(review_triggers.lock_gated(lock(*PINS, project=virtual), quiet))
        alone = lock(*PINS, project="")
        self.assertTrue(review_triggers.lock_gated(alone, pinned("httpx==1.0.0", project="")))
        self.assertFalse(review_triggers.lock_gated(alone, pinned("httpx==0.29", project="")))

    def test_a_side_missing_unreadable_or_misshapen_is_a_trigger(self) -> None:
        for before, after in (
            (None, LOCK),
            (LOCK, None),
            (LOCK, "package = ["),
            (LOCK, 'package = "x"'),
            (LOCK, "[[package]]\nversion = '1'\n"),
        ):
            with self.subTest(after):
                self.assertTrue(review_triggers.lock_gated(before, after))

    def test_judged_quiet_it_counts_for_nothing_and_unjudged_by_its_path(self) -> None:
        name = review_triggers.LOCK
        self.assertEqual(hit(name, quiet=[name]), [])
        self.assertEqual(review_triggers.planned([name]), "CI and the gates: uv.lock")
        self.assertEqual(review_triggers.ungated([name], lambda p: (LOCK, LOCK)), [name])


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

    def test_no_doc_agents_follow_pipes_into_it(self) -> None:
        # It reads git or `--paths`, never stdin: a piped command is answered
        # about something else.
        claude = SKILL.parents[2]
        docs = [ROOT / "CLAUDE.md", *claude.glob("skills/*/*.md"), *claude.glob("agents/*.md")]
        self.assertGreater(len(docs), 4, "are the skills and agents still read?")
        for doc in sorted(docs):
            self.assertIsNone(PIPED.search(doc.read_text(encoding="utf-8")), doc)

    def test_a_pipe_is_seen_however_it_is_spaced_or_wrapped(self) -> None:
        for piped in (
            "git diff --name-only | python3.14 -m tools.review_triggers",
            "git diff --name-only |python3 -m tools.review_triggers",
            "git diff --name-only |\n  python3.14 -m tools.review_triggers",
        ):
            self.assertIsNotNone(PIPED.search(piped), piped)
        self.assertIsNone(PIPED.search("`python3.14 -m tools.review_triggers --paths a | b`"))


class SkillPaths(unittest.TestCase):
    """How the skill is read, on a page made up here, so it is tested before the skill exists."""

    PAGE = (
        "# Independent review\n\n## When\n\n"
        "- **The sandbox**: `taskswarm/sandbox.py` and `agent_bin/`, in `make tools`.\n"
        "- **CI**: the `Makefile` and `.github/`.\n\n"
        "## Dispatch\n\n- `taskswarm/status.py` is named outside *When*.\n"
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
        found = uncovered(["taskswarm/status.py", "agent_bin/"])
        self.assertEqual(found, ["taskswarm/status.py"])


class Level(unittest.TestCase):
    def level(self, changed: int, *paths: str) -> str:
        return review_triggers.level(review_triggers.hits(list(paths)), changed)

    def test_a_small_change_is_medium_and_a_large_one_high(self) -> None:
        for path in ("Makefile", "taskswarm/store.py", "taskswarm/prompts/system.md"):
            with self.subTest(path):
                self.assertEqual(self.level(449, path), "medium")
                self.assertEqual(self.level(450, path), "high")

    def test_the_sandbox_and_the_money_are_high_however_small(self) -> None:
        self.assertEqual(self.level(1, "taskswarm/safeio.py"), "high")
        self.assertEqual(self.level(1, "taskswarm/config.py"), "high")
        self.assertEqual(self.level(1, "tools/x.py", "deploy/x.slice"), "high")


class Report(unittest.TestCase):
    def test_it_prints_the_triggers_and_the_level_or_says_none(self) -> None:
        self.assertEqual(
            review_triggers.report(["Makefile"], 1, 0), "CI and the gates: Makefile\nlevel: medium"
        )
        self.assertIn("no trigger", review_triggers.report(["README.md"], 1, 0))
        self.assertIn("no trigger", review_triggers.report([], 0, 0))

    def test_the_lines_added_and_removed_both_count(self) -> None:
        self.assertTrue(review_triggers.report(["Makefile"], 300, 150).endswith("level: high"))

    def test_a_large_change_is_a_refactor_and_high(self) -> None:
        said = review_triggers.report(["README.md"], 1001, 0)
        self.assertEqual(said, "refactor: 1001 lines added (over 1000)\nlevel: high")

    def test_planned_paths_are_judged_by_path_alone(self) -> None:
        said = review_triggers.planned(["taskswarm/sandbox.py"])
        self.assertEqual(said, "the sandbox and file safety: taskswarm/sandbox.py")
        self.assertIn("no trigger", review_triggers.planned(["README.md"]))

    def test_the_command_line_takes_planned_paths(self) -> None:
        command = [sys.executable, "-m", "tools.review_triggers", "--paths", "Makefile", "x.md"]
        done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout, "CI and the gates: Makefile\n")


def git(cwd: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


class CommandLine(unittest.TestCase):
    """`main` on a scratch repository: it asks git what the merge queue asks."""

    def setUp(self) -> None:
        hermetic = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.enterContext(mock.patch.dict(os.environ, hermetic))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        git(self.root, "init", "-q", "-b", "main")
        self.write("README.md", "# x\n")
        self.write("pyproject.toml", PYPROJECT)
        self.write("uv.lock", LOCK)
        self.commit("base")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")

    def write(self, path: str, text: str) -> None:
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)
        return git(self.root, "rev-parse", "HEAD")

    def main(self, head: str = "HEAD") -> str:
        return review_triggers.main(head, cwd=str(self.root))

    def test_a_branch_is_named_its_triggers_and_level_with_nothing_piped_in(self) -> None:
        self.write("tools/x.py", "x = 1\n" * 400)
        self.write("README.md", "# y\n" * 60)
        self.commit("tools")
        self.assertEqual(self.main(), "CI and the gates: tools/x.py\nlevel: high")

    def test_only_what_is_committed_counts(self) -> None:
        self.write("taskswarm/sandbox.py", "x = 1\n")
        self.assertIn("no trigger", self.main())

    def test_it_agrees_with_the_queue_for_the_same_head(self) -> None:
        self.write("taskswarm/sandbox.py", "x = 1\n")
        self.write("tools/x.py", "y = 2\n" * 1200)
        head = self.commit("both")
        git(self.root, "checkout", "-q", "--detach", "origin/main")
        queue = review_triggers.hits(repo.Clone(str(self.root)).changed(head), 1201)
        said = self.main(head).splitlines()
        self.assertEqual(said, [*queue, "level: high"])
        self.assertIn("refactor: 1201 lines added (over 1000)", said)

    def test_a_version_bump_in_pyproject_is_no_trigger_and_a_lint_setting_is(self) -> None:
        self.write("pyproject.toml", edited(('"ruff==0.17.3"', '"ruff==0.18.0"')))
        self.write("uv.lock", pinned("ruff==0.18.0"))
        self.commit("bump")
        self.assertIn("no trigger", self.main())
        self.write("pyproject.toml", edited(("line-length = 100", "line-length = 120")))
        self.commit("lint")
        self.assertEqual(self.main(), "CI and the gates: pyproject.toml\nlevel: medium")

    def test_a_new_pyproject_is_a_trigger(self) -> None:
        git(self.root, "rm", "-q", "pyproject.toml")
        git(self.root, "commit", "-q", "-m", "gone")
        git(self.root, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.write("pyproject.toml", PYPROJECT)
        self.commit("back")
        self.assertIn("CI and the gates: pyproject.toml", self.main())

    def test_each_row_of_the_dependency_rule_as_the_queue_judges_it(self) -> None:
        named = PROJECT.replace(
            '[{ name = "anthropic" }]', '[{ name = "anthropic" }, { name = "a" }]'
        )
        rows = {
            "removed": (
                edited(('"pytest>=8", ', "")),
                pinned("pytest", project=PROJECT.replace('{ name = "pytest" }, ', "")),
                [],
            ),
            "inside a major": (PYPROJECT, pinned("anthropic==2.17.0", "ruff==0.18.0"), []),
            "across a major": (PYPROJECT, pinned("anthropic==3.0.0"), ["uv.lock"]),
            "and its range": (
                edited(('"anthropic>=0.80"', '"anthropic>=3"')),
                pinned("anthropic==3.0.0"),
                ["uv.lock"],
            ),
            "added": (
                edited(('"anthropic>=0.80"', '"anthropic>=0.80", "a"')),
                pinned("a==1.0", project=named),
                ["pyproject.toml, uv.lock"],
            ),
        }
        for row, (pyproject, uv_lock, tripped) in rows.items():
            with self.subTest(row):
                git(self.root, "checkout", "-q", "-B", row.replace(" ", "-"), "origin/main")
                self.write("pyproject.toml", pyproject)
                self.write("uv.lock", uv_lock)
                head = self.commit(row)
                found = [f"CI and the gates: {paths}" for paths in tripped]
                clone = repo.Clone(str(self.root))
                queue = judge.Judge(mock.Mock(), clone, mock.Mock()).triggers(
                    {"head": head, "number": 1}
                )
                self.assertEqual(queue, found)
                level = "\n".join([*found, "level: medium"])
                self.assertEqual(self.main(head), level if found else review_triggers.NO_TRIGGER)

    def test_it_says_when_git_cannot_answer(self) -> None:
        with self.assertRaises(SystemExit) as failed:
            self.main("no-such-commit")
        self.assertIn("review-triggers: git diff failed", str(failed.exception))


if __name__ == "__main__":
    unittest.main()
