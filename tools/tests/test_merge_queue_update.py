"""`tools/merge_queue/update.py`: a watch that finds `main` changed the queue's
own code brings its checkout up to date and starts again, against real git
(`git_world.py`) and the fake GitHub."""

from __future__ import annotations

import contextlib
import io
import os
from argparse import Namespace
from collections.abc import Callable
from typing import IO
from unittest import mock

from tools.merge_queue import __main__ as cli
from tools.merge_queue import aftermath, checks, github, queue, repo, talk, update
from tools.merge_queue.state import LOCK, Held, acquire
from tools.tests.git_world import GitWorld, git
from tools.tests.queue_world import CI_OK, FakeHub
from tools.tests.queue_world import pull_request as pr


class Restarted(Exception):
    """`os.execv` in a test: the command line the queue would start again with."""

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        self.argv = argv


def exec_here(argv: list[str], lock: IO[str]) -> None:
    """What `os.execv` does to the lock: every Python object of the old code is
    gone, and the descriptor stays open, locked, at the same number."""
    fd = lock.fileno()
    spare = os.dup(fd)
    lock.close()
    os.dup2(spare, fd)
    os.close(spare)
    raise Restarted(argv)


def runs(argv: list[str], out: io.StringIO) -> int:
    with contextlib.redirect_stdout(out):
        return cli.main(argv)


class Checkout(GitWorld):
    """Which checkouts the queue may move: a clean `main` a fast-forward behind."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(mock.patch.object(repo, "CODE_ROOT", self.work))
        self.main = self.advance_main("tools/rule.py", "new rule\n")  # leaves it detached

    def behind_on_main(self) -> None:
        git(self.work, "checkout", "-q", "-B", "main", f"{self.main}~1")

    def test_a_clean_main_behind_by_a_fast_forward_is_brought_up(self) -> None:
        self.behind_on_main()
        (self.work / "notes.txt").write_text("untracked, in nobody's way\n")
        self.assertIsNone(update.checkout(self.main))
        self.assertEqual(update.bring_up(self.main)[1], "")
        self.assertEqual(git(self.work, "rev-parse", "HEAD"), self.main)
        self.assertTrue((self.work / "notes.txt").exists())

    def test_another_branch_or_a_detached_head_is_told_to_rebase(self) -> None:
        detached = update.checkout(self.main)
        assert detached is not None
        self.assertIn("is on a detached HEAD, not `main`", detached[0])
        self.assertEqual(detached[1], f"git -C {self.work} rebase origin/main")
        git(self.work, "checkout", "-q", "-b", "feat")
        self.assertIn("is on `feat`, not `main`", (update.checkout(self.main) or ("",))[0])

    def test_a_change_to_a_tracked_file_is_somebodys_work(self) -> None:
        self.behind_on_main()
        (self.work / "a.txt").write_text("being edited\n")
        changed = update.checkout(self.main)
        assert changed is not None
        self.assertIn("has changes to files git tracks", changed[0])
        self.assertEqual(changed[1], f"git -C {self.work} pull --ff-only origin main")
        git(self.work, "checkout", "-q", "-b", "feat")  # dirty on a branch: still dirty first
        self.assertEqual(
            update.checkout(self.main), (changed[0], f"git -C {self.work} rebase origin/main")
        )

    def test_a_main_with_commits_origin_lacks_is_not_moved(self) -> None:
        self.behind_on_main()
        self.commit("c.txt", "local\n", "a commit only here")
        ahead = update.checkout(self.main)
        assert ahead is not None
        self.assertIn(f"is not behind {self.main[:7]} by a fast-forward", ahead[0])

    def test_an_untracked_file_in_the_way_fails_the_fast_forward_and_stays(self) -> None:
        self.behind_on_main()
        (self.work / "tools").mkdir(exist_ok=True)
        (self.work / "tools/rule.py").write_text("mine\n")
        self.assertIsNone(update.checkout(self.main))
        self.assertIn("the fast-forward of", update.bring_up(self.main)[1])
        self.assertEqual((self.work / "tools/rule.py").read_text(), "mine\n")

    def test_only_a_watch_that_writes_updates_itself(self) -> None:
        self.behind_on_main()
        run = Namespace(mergeable=None, dry_run=False, watch=True)
        self.assertIsNone(update.blocker(run, self.main))
        for mode, said in (
            ({"dry_run": True}, "a dry run only reads"),
            ({"watch": False}, "a run of named pull requests does not update itself"),
            ({"mergeable": 12, "dry_run": True}, "`make mergeable` only reads"),
        ):
            blocked = update.blocker(Namespace(**{**vars(run), **mode}), self.main)
            self.assertIn(said, (blocked or ("",))[0])


class SelfUpdate(GitWorld):
    """A whole watch through `make queue`, merging a change to its own code."""

    def world(self) -> tuple[FakeHub, str, str]:
        """#1 changes the queue's code (the one rule file), #2 does not; both are
        green, and the watch runs from `work`, a clean `main` checkout."""
        loaded = self.advance_main("tools/rule.py", "old rule\n")
        own = self.branch("own", "tools/rule.py", "new rule\n")
        other = self.branch("other", "b.txt", "new\n")
        git(self.work, "checkout", "-q", "-B", "main", loaded)
        hub = FakeHub()
        hub.pulls = {
            1: pr(1, "2026-10-01", head=own, branch="own", labels=["queue"]),
            2: pr(2, "2026-10-02", head=other, branch="other", labels=["queue"]),
        }
        hub.green(*hub.pulls.values())
        hub.notes[1] = [("dev", f"## Independent review\nReviewed head: {own}\nVerdict: blocks")]
        merge = hub.merge

        def merged_into_main(number: int, sha: str) -> tuple[bool | None, str]:
            if number == 1:
                git(self.work, "push", "-q", "origin", f"{sha}:main")  # a fast-forward
            hub.pulls[number]["state"] = "merged"
            return merge(number, sha)

        hub.merge = merged_into_main
        self.patch_the_world(hub)
        return hub, loaded, own

    def patch_the_world(self, hub: FakeHub) -> None:
        """GitHub is `hub`; the queue's code is the one rule file, as `work` holds it."""
        code = mock.Mock(side_effect=lambda: repo.Code(self.head(), ("tools/rule.py",)))
        for target, name, value in (
            (repo, "CODE_ROOT", self.work),
            (repo.Code, "loaded", code),
            (repo.Clone, "repository", mock.Mock(return_value="o/r")),
            (repo.Clone, "ruleset", mock.Mock(return_value="{}")),
            (checks, "required", mock.Mock(return_value=[CI_OK])),
            (github, "GitHub", mock.Mock(return_value=hub)),
            (aftermath.Aftermath, "run", lambda _, pull: (True, ["cleaned."])),
            (queue, "IDLE_SECONDS", 0.1),
            (update, "restart", exec_here),
            (cli, "lock", self.closed_at_the_end(cli.lock)),
        ):
            self.enterContext(mock.patch.object(target, name, value))

    def closed_at_the_end(self, lock: Callable[..., IO[str]]) -> Callable[..., IO[str]]:
        """The lock as each run takes it, closed when the test ends as the process would."""

        def taken(*args: object) -> IO[str]:
            handle = lock(*args)
            self.addCleanup(handle.close)
            return handle

        return taken

    def head(self) -> str:
        return git(self.work, "rev-parse", "HEAD")

    def test_a_watch_from_a_clean_main_brings_itself_up_and_merges_the_next(self) -> None:
        hub, loaded, own = self.world()
        out = io.StringIO()
        with self.assertRaises(Restarted) as restarted:
            runs(["--watch", "--for", "0.05", "--root", str(self.work)], out)
        self.assertEqual(hub.merges, [1])  # #2 was green too, and waits for the new code
        self.assertEqual(self.head(), own)  # the checkout holds `main`'s code now
        with self.assertRaises(Held):
            acquire(self.work / ".git" / LOCK).close()  # the lock was never free
        again = restarted.exception.argv
        self.assertEqual(runs(again, out), 0)  # the new process, from the new code
        self.assertEqual(hub.merges, [1, 2])
        said = out.getvalue()
        self.assertIn(
            f"queue: updated: `main` changed the queue's own code (`tools/rule.py`):"
            f" {self.work} fast-forwarded {loaded[:7]}..{own[:7]}",
            said,
        )
        self.assertNotIn("stopped:", said)
        self.assertTrue(said.endswith('watch: resume: make queue ARGS="--watch --for 0.05"\n'))

    def test_a_watch_it_may_not_move_stops_saying_what_changed_and_how(self) -> None:
        hub, loaded, _ = self.world()
        git(self.work, "checkout", "-q", "-b", "mine")  # somebody's branch, at `main`
        out = io.StringIO()
        status = runs(["--watch", "--for", "0.05", "--root", str(self.work)], out)
        self.assertEqual((status, hub.merges, self.head()), (cli.OLD_STATUS, [1], loaded))
        said = out.getvalue()
        self.assertIn("queue: stopped: `main` changed the queue's own code since", said)
        self.assertIn(f"It did not bring itself up to date: {self.work} is on `mine`", said)
        self.assertIn(f"Run `git -C {self.work} rebase origin/main`, then run it again.", said)
        self.assertIn("exit 6: `main` changed the queue's own code;", said)
        self.assertNotIn("GitHub, the network", said)
        self.assertIn('watch: resume: make queue ARGS="--watch --for 0.05"', said)

    def test_a_machine_that_fails_during_the_update_stops_as_a_machine_does(self) -> None:
        hub, loaded, _ = self.world()
        down = talk.MachineDown("git status: No space left on device")
        self.enterContext(mock.patch.object(update, "checkout", side_effect=down))
        out = io.StringIO()
        status = runs(["--watch", "--for", "0.05", "--root", str(self.work)], out)
        self.assertEqual((status, hub.merges, self.head()), (cli.DOWN_STATUS, [1], loaded))
        said = out.getvalue()
        self.assertIn("queue: stopped: git status: No space left on device", said)
        self.assertIn('watch: resume: make queue ARGS="--watch --for 0.05"', said)

    def test_a_watch_that_cannot_start_again_still_gives_its_resume_line(self) -> None:
        _, _, own = self.world()
        git(self.work, "push", "-q", "origin", f"{own}:main")  # changed before it starts
        no_memory = OSError(12, "Cannot allocate memory")
        self.enterContext(mock.patch.object(update, "restart", side_effect=no_memory))
        out = io.StringIO()
        status = runs(["--watch", "--for", "0.05", "--root", str(self.work)], out)
        self.assertEqual((status, self.head()), (cli.OLD_STATUS, own))
        said = out.getvalue()
        self.assertIn("queue: stopped: the watch could not start again:", said)
        self.assertTrue(said.endswith('watch: resume: make queue ARGS="--watch --for 0.05"\n'))
