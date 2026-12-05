"""`.claude/`: the edit hook does what `settings.json` wires it for, the
permission rules hold `main`, and the agent definitions are the ones the
skills dispatch.

The hook runs against scratch repositories with a stand-in `ruff` that records
how it was called, so nothing here needs the project's environment installed.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLAUDE = ROOT / ".claude"
SETTINGS = CLAUDE / "settings.json"
FORMAT = CLAUDE / "hooks/format-python.sh"
# A stand-in tool: one line per call, `<its path>|<where it ran>|<its arguments>`.
RECORD = '#!/bin/sh\necho "$0|$PWD|$*" >> "$CALLS"\n'
# Git as a fresh machine has it: nothing a hook under test could read from the
# developer's config.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def git(cwd: Path, *args: str) -> str:
    env = {**os.environ, **GIT_ENV}
    done = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def stand_in(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(RECORD)
    path.chmod(0o755)
    return path


class FormatPython(unittest.TestCase):
    """The project is a scratch repository with its own `.venv/bin/ruff`."""

    def setUp(self) -> None:
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = self.checkout(self.tmp / "project")
        self.calls = self.tmp / "calls"
        self.env = {**os.environ, **GIT_ENV, "CALLS": str(self.calls)}
        self.env["CLAUDE_PROJECT_DIR"] = str(self.project)

    def checkout(self, where: Path) -> Path:
        where.mkdir(parents=True)
        git(where, "init", "--quiet", "--initial-branch=main")
        stand_in(where / ".venv/bin/ruff")
        return where

    def edit(self, payload: str) -> list[str]:
        done = subprocess.run(
            [str(FORMAT)], input=payload, env=self.env, capture_output=True, text=True, check=False
        )
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def edited(self, path: Path) -> list[str]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")
        return self.edit(json.dumps({"tool_input": {"file_path": str(path)}}))

    def test_python_is_formatted_with_the_checkouts_own_ruff(self) -> None:
        path = self.project / "tools/x.py"
        ruff = str(self.project / ".venv/bin/ruff")
        self.assertEqual(
            self.edited(path),
            [
                f"{ruff}|{self.project}|check --quiet --force-exclude --select I --fix {path}",
                f"{ruff}|{self.project}|format --quiet --force-exclude {path}",
            ],
        )

    def test_a_worktree_under_the_project_formats_with_its_own_ruff(self) -> None:
        git(self.project, "commit", "--quiet", "--allow-empty", "-m", "first")
        tree = self.project / ".claude/worktrees/1-x"
        git(self.project, "worktree", "add", "--quiet", str(tree))
        stand_in(tree / ".venv/bin/ruff")
        calls = self.edited(tree / "taskswarm/x.py")
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(c.startswith(f"{tree}/.venv/bin/ruff|{tree}|") for c in calls))

    def test_a_file_outside_the_project_is_left_alone(self) -> None:
        other = self.checkout(self.tmp / "other")
        self.assertEqual(self.edited(other / "tools/x.py"), [])

    def test_a_checkout_without_the_tool_is_left_alone(self) -> None:
        # Not even with a `ruff` on the PATH: it may be off the pin.
        (self.project / ".venv/bin/ruff").unlink()
        on_path = stand_in(self.tmp / "bin/ruff").parent
        self.env["PATH"] = f"{on_path}:{self.env['PATH']}"
        self.assertEqual(self.edited(self.project / "tools/x.py"), [])

    def test_a_file_that_is_not_python_is_left_alone(self) -> None:
        self.assertEqual(self.edited(self.project / "README.md"), [])

    def test_a_payload_that_names_no_file_is_not_an_error(self) -> None:
        missing = json.dumps({"tool_input": {"file_path": str(self.project / "gone.py")}})
        for payload in ("", "not json", "{}", missing):
            with self.subTest(payload):
                self.assertEqual(self.edit(payload), [])


def matches(rule: str, command: str) -> bool:
    """Whether a `Bash(...)` permission rule covers `command`: anchored at both
    ends, `*` standing for anything, and a trailing ` *` also for nothing."""
    pattern = rule.removeprefix("Bash(").removesuffix(")")
    if pattern.endswith(" *") and command == pattern[:-2]:
        return True
    return re.fullmatch(re.escape(pattern).replace(r"\*", ".*"), command) is not None


# The ways to name `main` in a leased force push that the deny rules catch, and
# the two flags that push every branch. Not caught: a glob or matching refspec
# (`'+*:*'`, `:`), whose `*` a rule cannot name since `*` is its own wildcard,
# and a destination git completes to `main` (`HEAD:heads/main`). The ruleset
# on `main` is the lock that holds whatever the patterns miss
# (`test_ci_workflow.py`).
ONTO_MAIN = (
    "origin main",
    "origin HEAD:main",
    "origin HEAD:refs/heads/main",
    "origin +main",
    "origin main --no-verify",
    "origin main feat/x",
    "-u origin feat/x:main",
    "origin --all",
    "--mirror origin",
)


def fields(text: str) -> dict[str, str]:
    """An agent definition's front-matter fields."""
    return dict(line.split(": ", 1) for line in text.split("---\n")[1].splitlines())


class Settings(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        self.allow = self.settings["permissions"]["allow"]
        self.deny = self.settings["permissions"]["deny"]

    def test_every_hook_settings_names_exists_and_runs(self) -> None:
        commands = [
            hook["command"]
            for entries in self.settings["hooks"].values()
            for entry in entries
            for hook in entry["hooks"]
        ]
        self.assertTrue(commands, "settings.json wires no hook: is it still read?")
        for command in commands:
            # As the shell reads it, in a project whose path has a space.
            script = f'CLAUDE_PROJECT_DIR="/a b"; printf %s {command}'
            said = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True)
            path = ROOT / Path(said.stdout).relative_to("/a b")
            self.assertTrue(path.is_file() and os.access(path, os.X_OK), command)

    def test_a_leased_force_push_of_a_branch_needs_no_prompt(self) -> None:
        for args in ("", " origin 25-port-goldstandard-tools", " -u origin fix/12-crash"):
            command = f"git push --force-with-lease{args}"
            with self.subTest(command):
                self.assertTrue(any(matches(rule, command) for rule in self.allow))
                self.assertFalse(any(matches(rule, command) for rule in self.deny))

    def test_a_force_push_that_names_main_or_every_branch_is_denied(self) -> None:
        for args in ONTO_MAIN:
            command = f"git push --force-with-lease {args}"
            with self.subTest(command):
                self.assertTrue(any(matches(rule, command) for rule in self.deny))

    def test_the_matcher_reads_rules_as_claude_code_does(self) -> None:
        self.assertTrue(matches("Bash(git push *)", "git push"))
        self.assertFalse(matches("Bash(git push * main)", "git push origin main-x"))
        self.assertTrue(matches("Bash(git push *--all*)", "git push origin --all"))

    def test_no_attribution_lines_in_the_object_form(self) -> None:
        # The object form: an older Claude Code rejects a bare `false` and skips
        # the whole file, hooks included.
        self.assertEqual(
            self.settings["attribution"], {"commit": "", "pr": "", "sessionUrl": False}
        )


def definition(name: str) -> str:
    """The text of the agent definition `name`."""
    return (CLAUDE / f"agents/{name}.md").read_text(encoding="utf-8")


# What a copy of an agent definition may change: what it is called and what runs it.
OWN_FIELDS = ("name", "description", "model")


def drift(base: str, copy: str) -> list[str]:
    """The fields, and the body, that `copy` changes of `base` beyond [`OWN_FIELDS`]."""
    old, new = fields(base), fields(copy)
    keys = sorted((old.keys() | new.keys()) - set(OWN_FIELDS))
    changed = [key for key in keys if old.get(key) != new.get(key)]
    body = base.split("---\n", 2)[2] != copy.split("---\n", 2)[2]
    return changed + (["the body"] if body else [])


class Agents(unittest.TestCase):
    def test_each_agent_is_named_for_its_file(self) -> None:
        for path in sorted((CLAUDE / "agents").glob("*.md")):
            with self.subTest(path.name):
                front = fields(path.read_text(encoding="utf-8"))
                self.assertEqual(front["name"], path.stem)
                self.assertTrue(front["description"].strip())

    def test_the_reviewer_has_no_tool_that_writes_a_file(self) -> None:
        front = (CLAUDE / "agents/reviewer.md").read_text(encoding="utf-8").split("---\n")[1]
        (line,) = re.findall(r"(?m)^disallowedTools: (.*)$", front)
        self.assertLessEqual({"Edit", "Write", "NotebookEdit"}, set(line.split(", ")))
        self.assertRegex(front, r"(?m)^isolation: worktree$")

    def test_the_sonnet_coder_is_the_coder_on_sonnet(self) -> None:
        coder, sonnet = (definition(name) for name in ("coder", "coder-sonnet"))
        self.assertEqual(fields(sonnet)["model"], "sonnet")
        self.assertEqual(fields(coder)["model"], "opus")
        why = "coder-sonnet.md is coder.md but for name, description and model: edit both alike"
        self.assertEqual(drift(coder, sonnet), [], why)

    def test_drift_is_what_a_copy_changes_beyond_its_own_three_fields(self) -> None:
        coder = definition("coder")
        renamed = coder.replace("name: coder\n", "name: other\n").replace("model: opus", "model: x")
        self.assertEqual(drift(coder, renamed), [])
        self.assertEqual(drift(coder, coder.replace("Never merge", "Merge")), ["the body"])
        isolated = coder.replace("model: opus\n", "model: opus\nisolation: worktree\n")
        self.assertEqual(drift(coder, isolated), ["isolation"])

    def test_the_reviewer_stays_on_opus(self) -> None:
        # Whatever model the coder ran on, the review of its branch does not.
        text = (CLAUDE / "agents/reviewer.md").read_text(encoding="utf-8")
        self.assertEqual(fields(text)["model"], "opus")

    def test_every_agent_a_skill_dispatches_is_defined(self) -> None:
        defined = {path.stem for path in (CLAUDE / "agents").glob("*.md")}
        dispatched = set()
        for skill in sorted((CLAUDE / "skills").glob("*/SKILL.md")):
            named = set(re.findall(r'subagent_type: "([\w-]+)"', skill.read_text()))
            dispatched |= named
            self.assertLessEqual(named - {"fork"}, defined, skill)
        self.assertLessEqual({"coder", "reviewer"}, dispatched, "is a dispatch still read?")
        for named in ("coder-sonnet", "merge-fixer"):
            self.assertIn(named, defined, "the skills send work to it by name")


if __name__ == "__main__":
    unittest.main()
