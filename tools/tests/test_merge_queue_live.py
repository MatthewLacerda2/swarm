"""`tools/merge_queue/live.py`: a pull request that moves the `anthropic` SDK in
`uv.lock` waits for a person's `Live check` record naming its head, whoever
wrote it (Dependabot included), and `make mergeable` says the command."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tools.merge_queue import __main__ as cli
from tools.merge_queue import judge, live
from tools.merge_queue.state import Memory
from tools.tests.queue_world import CI_OK, FakeClone, FakeHub, make_queue
from tools.tests.queue_world import pull_request as pr

LOCK = """version = 1
requires-python = ">=3.14"

[[package]]
name = "anthropic"
version = "{}"
source = {{ registry = "https://pypi.org/simple" }}

[[package]]
name = "ruff"
version = "{}"
"""
OLD, NEW = LOCK.format("2.10.0", "0.17.3"), LOCK.format("2.16.0", "0.17.3")
RECORD = "## Live check\nChecked head: {}\n\nlive-check-20261205-101500: US$ 0.08, worked."
HERMETIC = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
# What Dependabot writes: nobody here writes it, and nothing in it names a check.
DEPENDABOT = "Bumps the uv-minor group with 2 updates: anthropic and ruff."


class Versions(unittest.TestCase):
    def test_the_resolved_version_is_read_from_the_lock(self) -> None:
        self.assertEqual(live.version(OLD), "2.10.0")
        self.assertIsNone(live.version(None))
        self.assertIsNone(live.version(LOCK.replace("anthropic", "httpx").format("1", "2")))
        self.assertEqual(live.version("[[package]\nname ="), live.UNREADABLE)

    def test_only_a_moved_sdk_is_a_change(self) -> None:
        self.assertEqual(live.change(OLD, NEW), ("2.10.0", "2.16.0"))
        self.assertIsNone(live.change(OLD, LOCK.format("2.10.0", "0.18.0")))
        self.assertEqual(live.change(OLD, "not = [toml"), ("2.10.0", live.UNREADABLE))
        # Owed whatever the base had: a `main` with a broken lock waves nothing through.
        self.assertEqual(live.change("x = [", "x = ["), (live.UNREADABLE, live.UNREADABLE))

    def test_every_resolution_of_the_sdk_counts(self) -> None:
        forked = OLD + '\n[[package]]\nname = "anthropic"\nversion = "2.9.0"\n'
        self.assertEqual(live.version(forked), "2.10.0 and 2.9.0")
        moved = forked.replace('"2.9.0"', '"2.16.0"')
        self.assertEqual(live.change(forked, moved), ("2.10.0 and 2.9.0", "2.10.0 and 2.16.0"))


def git(cwd: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
    done = subprocess.run(["git", *who, *args], cwd=cwd, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class TheCommand(unittest.TestCase):
    """The printed lines, pasted into bash from another worktree of the clone,
    with the run's `make` swapped for reading what the worktree holds."""

    def setUp(self) -> None:
        self.enterContext(mock.patch.dict(os.environ, HERMETIC))
        self.place = Path(self.enterContext(tempfile.TemporaryDirectory()))
        origin, main = self.place / "origin.git", self.place / "main"
        git(self.place, "init", "-q", "--bare", "-b", "main", str(origin))
        git(self.place, "init", "-q", "-b", "main", str(main))
        git(main, "remote", "add", "origin", str(origin))
        (main / "uv.lock").write_text(OLD)
        (main / "taskswarm").mkdir()
        (main / "taskswarm" / "__init__.py").write_text("")
        git(main, "add", "uv.lock", "taskswarm")
        git(main, "commit", "-q", "-m", "base")
        git(main, "push", "-q", "origin", "HEAD:main")
        (main / "uv.lock").write_text(NEW)
        git(main, "commit", "-q", "-am", "bump")
        git(main, "push", "-q", "origin", "HEAD:refs/pull/9/head")  # GitHub's ref for it
        self.head = git(main, "rev-parse", "HEAD")
        git(main, "reset", "-q", "--hard", "HEAD~1")
        (main / "taskswarm" / "config.local.toml").write_text('api_key_file = "/k"\n')
        git(main, "worktree", "add", "-q", "--detach", str(self.place / "other"))

    def test_it_runs_the_head_with_the_main_checkouts_local_config_and_again(self) -> None:
        lines, where = live.command(9, self.head), live.worktree(9, self.head)
        lines[-1] = f"cat {where}/uv.lock {where}/taskswarm/config.local.toml"
        for _ in range(2):  # pasted again after a failed run: the worktree is reused
            script = ["bash", "-c", "\n".join(lines)]
            done = subprocess.run(script, cwd=self.place / "other", capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn('version = "2.16.0"', done.stdout)
            self.assertIn('api_key_file = "/k"', done.stdout)


class TheRecord(unittest.TestCase):
    def test_a_person_of_the_repository_writes_it(self) -> None:
        sha = "c" * 40
        body = RECORD.format(sha)
        self.assertEqual(live.records([("me", body, "OWNER")]), [sha])
        self.assertEqual(live.records([("ally", body, "collaborator")]), [sha])
        self.assertEqual(live.records([("stranger", body, "NONE")]), [])
        self.assertEqual(live.records([("dependabot[bot]", body, "NONE")]), [])
        self.assertEqual(live.records([("me", body)]), [])

    def test_the_heading_must_open_the_comment(self) -> None:
        sha = "c" * 40
        self.assertEqual(live.records([("me", f"Live check: pending\n{sha}", "OWNER")]), [])
        self.assertEqual(live.records([("me", "## Live check (second run)", "OWNER")]), [""])

    def test_without_a_record_it_says_what_is_missing_and_the_command(self) -> None:
        head = "d" * 40
        ok, lines = live.verdict(("2.10.0", "2.16.0"), [], 9, head, lambda sha: False)
        self.assertFalse(ok)
        said = "\n".join(lines)
        self.assertIn("from 2.10.0 to 2.16.0, and no `Live check` record names its head", said)
        self.assertIn(
            f"git worktree add --detach .claude/worktrees/live-check-9-ddddddd {head}", said
        )
        self.assertIn("make -C .claude/worktrees/live-check-9-ddddddd live-check", said)
        self.assertIn(f"`Checked head: {head}`", said)
        self.assertIn("main checkout's `smoke-log.local.md`", said)

    def test_an_older_head_counts_only_for_a_clean_rebase(self) -> None:
        old, head = "e" * 40, "f" * 40
        moved = ("2.10.0", "2.16.0")
        self.assertTrue(live.verdict(moved, [old], 9, head, lambda sha: sha == old)[0])
        ok, lines = live.verdict(moved, [old], 9, head, lambda sha: False)
        self.assertFalse(ok)
        self.assertIn(f"names {old}", lines[0])


class Queue(unittest.TestCase):
    def setUp(self) -> None:
        self.hub, self.clone = FakeHub(), FakeClone()
        self.out = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.out))

    def bump(self, number: int, head_lock: str = NEW) -> dict:
        """Dependabot's pull request moving `uv.lock`, green, with no assignee."""
        pull = pr(number, author="dependabot[bot]", body=DEPENDABOT)
        pull["branch"] = "dependabot/uv/uv-minor-63c0d59e0c"
        self.hub.green(pull)
        self.clone.paths[pull["head"]] = ["uv.lock"]
        self.clone.at[(self.clone.main, "uv.lock")] = OLD
        self.clone.at[(pull["head"], "uv.lock")] = head_lock
        return pull

    def sweep(self, pull: dict) -> bool:
        return make_queue(self.hub, self.clone).sweep([pull])

    def test_dependabots_sdk_bump_waits_for_a_persons_record(self) -> None:
        pull = self.bump(9)
        self.assertFalse(self.sweep(pull))
        self.assertIn("HANDED BACK #9: it changes `anthropic` in `uv.lock`", self.out.getvalue())
        self.hub.notes[9] = [("dependabot[bot]", RECORD.format(pull["head"]), "NONE")]
        self.assertFalse(self.sweep(pull))
        self.hub.notes[9].append(("me", RECORD.format(pull["head"]), "OWNER"))
        self.assertTrue(self.sweep(pull))
        self.assertEqual(self.hub.merges, [9])

    def test_a_push_after_the_record_owes_a_new_run(self) -> None:
        pull = self.bump(9)
        self.hub.notes[9] = [("me", RECORD.format("b" * 40), "OWNER")]
        self.assertFalse(self.sweep(pull))
        self.assertIn("names " + "b" * 40, self.out.getvalue())
        self.clone.same.add(frozenset(("b" * 40, pull["head"])))  # a clean rebase of it
        self.clone.at[("b" * 40, "uv.lock")] = NEW  # with the same lock
        self.assertTrue(self.sweep(pull))

    def test_a_clean_rebase_that_brought_in_another_lock_owes_a_new_run(self) -> None:
        pull, old = self.bump(9), "b" * 40
        self.hub.notes[9] = [("me", RECORD.format(old), "OWNER")]
        self.clone.same.add(frozenset((old, pull["head"])))  # a clean rebase of it...
        self.clone.at[(old, "uv.lock")] = NEW.replace("0.17.3", "0.17.2")  # ...onto a new lock
        self.assertFalse(self.sweep(pull))
        self.assertIn("names " + old, self.out.getvalue())

    def test_a_lock_change_that_leaves_the_sdk_merges_without_one(self) -> None:
        pull = self.bump(9, head_lock=LOCK.format("2.10.0", "0.18.0"))
        self.assertTrue(self.sweep(pull))

    def test_mergeable_says_what_is_missing_and_the_command(self) -> None:
        pull = self.bump(9)
        self.hub.pulls[9] = pull
        # FakeHub and FakeClone answer what GitHub and git would, without being them.
        gate = judge.MainGate(self.hub, self.clone, [CI_OK], Memory(None), True)  # ty: ignore[invalid-argument-type]
        # FakeHub and FakeClone answer what GitHub and git would, without being them.
        status = cli.mergeable(self.hub, self.clone, judge.Judge(self.hub, self.clone, gate), 9)  # ty: ignore[invalid-argument-type]
        self.assertEqual(status, cli.HANDED_STATUS)
        said = self.out.getvalue()
        self.assertIn("mergeable #9: no", said)
        self.assertIn("git fetch origin pull/9/head && \\\n", said)
        self.assertIn(f"make -C .claude/worktrees/live-check-9-{pull['head'][:7]} live-check", said)
