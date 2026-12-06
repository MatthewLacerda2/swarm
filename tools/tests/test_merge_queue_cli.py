"""`tools/merge_queue/__main__.py`: what the command line accepts, the line
that resumes a run, and how a run that stops says so."""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from tools.merge_queue import __main__ as cli
from tools.merge_queue import repo, update
from tools.tests.queue_world import FakeClone, FakeHub, make_queue


def refused(*argv: str) -> bool:
    with contextlib.redirect_stderr(io.StringIO()), contextlib.suppress(SystemExit):
        cli.parse(list(argv))
        return False
    return True


class Parse(unittest.TestCase):
    def test_names_or_a_watch_never_both_nor_neither(self) -> None:
        self.assertFalse(refused("12", "14"))
        self.assertFalse(refused("--watch"))
        self.assertTrue(refused())
        self.assertTrue(refused("12", "--watch"))

    def test_mergeable_is_one_pull_request_and_read_only(self) -> None:
        self.assertTrue(cli.parse(["--mergeable", "12"]).dry_run)
        self.assertTrue(refused("--mergeable", "12", "14"))

    def test_a_watch_is_bounded(self) -> None:
        self.assertTrue(refused("--watch", "--for", str(cli.CAP_MINUTES + 1)))
        self.assertTrue(refused("--watch", "--for", "0"))


class Resume(unittest.TestCase):
    def test_a_named_run_resumes_every_name_whose_turn_is_not_over(self) -> None:
        opts = cli.parse(["12", "14", "16"])
        queue = make_queue(FakeHub(), FakeClone())
        queue.ended = {14}
        self.assertEqual(cli.resume(opts, queue), 'queue: resume: make queue PRS="12 16"')
        queue.ended = {12, 14, 16}
        self.assertEqual(cli.resume(opts, queue), "")

    def test_a_watch_resumes_as_a_watch(self) -> None:
        opts = cli.parse(["--watch", "--for", "30"])
        queue = make_queue(FakeHub(), FakeClone())
        self.assertEqual(
            cli.resume(opts, queue), 'watch: resume: make queue ARGS="--watch --for 30"'
        )


class Stopped(unittest.TestCase):
    def test_old_queue_code_in_a_dry_run_says_what_changed_and_the_command(self) -> None:
        old = repo.OldCode("`main` changed the queue's own code (`tools/x.py`).", ["tools/x.py"])
        out = io.StringIO()
        with (
            mock.patch.object(repo.Clone, "repository", return_value="o/r"),
            mock.patch.object(repo.Clone, "fetch", side_effect=old),
            mock.patch.object(update, "checkout", return_value=None),  # a clean `main`
            contextlib.redirect_stdout(out),
        ):
            status = cli.main(["--watch", "--dry-run"])
        self.assertEqual(status, cli.OLD_STATUS)
        said = out.getvalue()
        self.assertIn("queue: stopped: `main` changed the queue's own code (`tools/x.py`).", said)
        self.assertIn("It did not bring itself up to date: a dry run only reads", said)
        self.assertIn(f"Run `git -C {repo.CODE_ROOT} pull --ff-only origin main`", said)
        self.assertIn("exit 6: `main` changed the queue's own code;", said)
        self.assertNotIn("GitHub, the network", said)


class StartAgain(unittest.TestCase):
    def test_the_same_watch_carries_its_end_its_lock_and_its_hand_backs(self) -> None:
        opts = cli.parse(["--watch", "--for", "30", "--poll", "5", "--until", "1234.5"])
        queue = make_queue(FakeHub(), FakeClone())
        lock = mock.Mock(fileno=mock.Mock(return_value=7))
        argv = cli.carried(opts, queue, lock)
        again = cli.parse(argv)
        self.assertEqual((again.watch_for, again.poll, again.label), (30, 5, "queue"))
        self.assertEqual((again.until, again.lock_fd, again.handed), (1234.5, 7, []))
        self.assertEqual(
            cli.resume(again, queue), 'watch: resume: make queue ARGS="--watch --for 30"'
        )

    def test_what_is_still_handed_back_is_carried_and_a_merge_drops_it(self) -> None:
        opts = cli.parse(["--watch", "--until", "1", "--handed", "4", "--handed", "9"])
        lock = mock.Mock(fileno=mock.Mock(return_value=7))
        self.assertEqual(cli.parse(cli.carried(opts, None, lock)).handed, [4, 9])
        queue = make_queue(FakeHub(), FakeClone())
        queue.handed = {4: "CI failed", 5: "a conflict"}  # #9 merged since: not carried
        self.assertEqual(cli.parse(cli.carried(opts, queue, lock)).handed, [4, 5])
        queue.handed.clear()
        self.assertEqual(cli.parse(cli.carried(opts, queue, lock)).handed, [])

    def test_the_interpreter_starts_as_it_did(self) -> None:
        started = ["python3.14", "-I", "-X", "dev", "-m", "tools.merge_queue", "--watch"]
        self.assertEqual(update.interpreter_flags(started), ["-I", "-X", "dev"])
        self.assertEqual(update.interpreter_flags(["python3.14", "-c", "pass"]), [])


if __name__ == "__main__":
    unittest.main()
