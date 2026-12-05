"""`run`'s worktree of the base: one per run, the change's tests laid over it,
removed however the run ends, and refused up front when there is no `uv`."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from tools import regression, regression_runners
from tools.tests.test_regression_run import FIXED, ScratchRepository

# Hangs on the base, after starting a process of its own that would outlive it.
HANGS = """import subprocess, time, unittest
from pathlib import Path
from tools import thing
class T(unittest.TestCase):
    def test_double(self):
        if thing.double(3) != 6:
            child = subprocess.Popen(["sleep", "60"])
            Path({pidfile!r}).write_text(str(child.pid))
            time.sleep(60)
"""
# Starts a process of its own, says its pid, and waits. The pid is written
# whole, then moved into place, so its file is never there half written.
STARTS = """import os, subprocess, sys, time
child = subprocess.Popen(["sleep", "60"])
open(sys.argv[1] + ".tmp", "w").write(str(child.pid))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(60)
"""
PYTEST_FIX = "from tools import thing\n\ndef test_double():\n    assert thing.double(3) == 6\n"


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class BaseWorktree(ScratchRepository):
    def project_fix(self) -> None:
        """A fix whose test is the project's, run with pytest under uv."""
        self.write("tools/thing.py", FIXED)
        self.write("tests/conftest.py", "SHARED = 1\n")
        self.commit("tests/test_thing.py", PYTEST_FIX)

    def test_each_run_has_a_worktree_of_its_own(self) -> None:
        # Two runs at once must not share a worktree, or the environment uv makes in it.
        with (
            regression.base_worktree(self.root, self.base) as one,
            regression.base_worktree(self.root, self.base) as other,
        ):
            self.assertNotEqual(one, other)
            self.assertTrue((one / "tools/thing.py").is_file())
            self.assertTrue((other / "tools/thing.py").is_file())
        self.assertFalse(one.exists() or other.exists())
        self.assertEqual(self.worktrees().count("\n"), 0, self.worktrees())

    def test_a_project_test_runs_in_the_base_with_its_helpers_laid_over(self) -> None:
        self.project_fix()
        seen: list[tuple] = []

        def runs(t, tree, scratch, uv):
            laid = (tree / "tests/conftest.py").is_file(), (tree / t.path).is_file()
            seen.append((t, (tree / "tools/thing.py").read_text(), laid, uv))
            return regression_runners.FAILED

        with (
            mock.patch.object(regression, "uv_ready", return_value=[]),
            mock.patch.object(regression, "run_target", runs),
        ):
            self.assertEqual(self.run_step()[0], 0)
        (t, thing, laid, uv) = seen[0]
        self.assertEqual((t.runner, t.path), ("pytest", "tests/test_thing.py"))
        self.assertEqual(t.tests, ("tests/test_thing.py::test_double",))
        self.assertNotEqual(thing, FIXED, "the base's code, not the fix's, is what runs")
        self.assertEqual((laid, uv), ((True, True), regression.DEFAULT_UV))

    def test_no_uv_refuses_the_whole_run_up_front(self) -> None:
        self.project_fix()
        with (
            mock.patch.object(regression.shutil, "which", return_value=None),
            mock.patch.object(regression, "base_worktree") as worktree,
        ):
            code, out = self.run_step()
        self.assertEqual(code, 1)
        worktree.assert_not_called()
        self.assertIn("there is no `uv`", out)
        self.assertNotIn("cannot be judged", out)

    def test_a_tools_test_needs_no_uv(self) -> None:
        self.fix()
        with mock.patch.object(regression.shutil, "which", return_value=None):
            self.assertEqual(self.run_step()[0], 0)

    def test_a_timeout_fails_and_kills_what_the_test_started(self) -> None:
        pidfile = self.root / "child.pid"
        self.write("tools/thing.py", FIXED)
        self.commit("tools/tests/test_thing.py", HANGS.format(pidfile=str(pidfile)))
        with mock.patch.object(regression_runners, "TIMEOUT", 2):
            self.assertEqual(self.run_step()[0], 0)
        pid = int(Path(pidfile).read_text())
        deadline = time.monotonic() + 5
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid), "the test's own child outlived the timeout")


def group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    return True


class Interrupted(unittest.TestCase):
    """A Ctrl-C (or any other error) in the wait kills the whole run, which the
    terminal's interrupt never reaches, and is raised again."""

    def call(self, interrupted: Callable[[subprocess.Popen], None]) -> subprocess.Popen:
        """`call` on `STARTS`, its wait replaced by `interrupted(proc)`."""
        started: list[subprocess.Popen] = []

        def wait(proc: subprocess.Popen, timeout: float | None = None) -> tuple[str, str]:
            started.append(proc)
            interrupted(proc)
            raise KeyboardInterrupt

        with (
            mock.patch.object(subprocess.Popen, "communicate", wait),
            self.assertRaises(KeyboardInterrupt),
        ):
            regression_runners.call([sys.executable, "-c", STARTS, self.pidfile], Path.cwd(), {})
        proc = started[0]
        assert proc.stdout is not None
        self.addCleanup(proc.stdout.close)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            self.fail("the run outlived the interrupt")
        return proc

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pidfile = str(Path(scratch.name) / "child.pid")

    def test_an_interrupt_kills_what_the_test_started_and_goes_on(self) -> None:
        def started(proc: subprocess.Popen) -> None:
            deadline = time.monotonic() + 10
            while not Path(self.pidfile).is_file() and time.monotonic() < deadline:
                time.sleep(0.05)

        proc = self.call(started)
        self.assertEqual(proc.returncode, -signal.SIGKILL)
        pid = int(Path(self.pidfile).read_text())
        deadline = time.monotonic() + 5
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(pid), "the test's own child outlived the interrupt")

    def test_a_run_already_gone_still_raises_the_interrupt(self) -> None:
        def gone(proc: subprocess.Popen) -> None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
            deadline = time.monotonic() + 5
            while group_alive(proc.pid) and time.monotonic() < deadline:
                time.sleep(0.05)  # what it started is reaped by init
            self.assertFalse(group_alive(proc.pid))

        self.call(gone)
