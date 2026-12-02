"""How `tools/regression.py` runs one target on the base, and judges it.

A target is one test file a runner runs by name: a pytest file of `tests/`,
run with `uv run pytest` as the project's own tests are, or a unittest file of
`tools/`. It runs only the tests the change adds or changes
(`tools/regression_names.py` finds them, and says when there are none to find:
then the whole file runs). Each run ends in one of three outcomes:

    failed   a test failed: the bug shows on the base, which is the point
    passed   every test passed: the test does not reproduce the bug
    broken   nothing could be judged: the file does not import, no test ran,
             or every failure is a name the base lacks

A name the base lacks is what a test calling only the fix's new API fails
with on any base, so it proves nothing: `ImportError`, `NameError`,
`AttributeError` (but not on `None`, which is how a bug usually shows), and a
`TypeError` for a signature the base lacks: an unexpected keyword argument,
too many positional ones, or a missing one.

What a pattern cannot see still counts as a failure: a new constant the base
reads as something else, a refusal the fix adds. Only the tests that run are
judged, so an older test of the same file failing on the base counts only when
the file runs whole.

Only a test body's failure counts: pytest's setup errors (a fixture that
fails) are broken, not failed. A run past `TIMEOUT` has failed: a hung test is
the bug showing, and its whole process group is killed.

Pure but for `call`, `kill` and `run_target`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import NamedTuple

PASSED, FAILED, BROKEN = "passed", "failed", "broken"
TIMEOUT = 600  # seconds per target

_PY_MISSING = re.compile(
    r"^(?:\w+\.)*(?:ImportError|ModuleNotFoundError|NameError|AttributeError)\b"
)
_PY_NONE = re.compile(r"^AttributeError: 'NoneType' object")
_PY_SIGNATURE = re.compile(
    r"^TypeError: .*(?:got an unexpected keyword argument"
    r"|takes .* positional arguments? but \d+ (?:was|were) given"
    r"|missing \d+ required (?:positional|keyword-only) arguments?)"
)


class Target(NamedTuple):
    """One test file, `path` from the repository's root, and `tests`, what of
    it runs (every test, if none): pytest node ids, unittest qualified names."""

    runner: str
    path: str
    tests: tuple[str, ...] = ()

    def __str__(self) -> str:
        return f"{self.runner} {self.path}"


def py_missing(failure: str) -> bool:
    if _PY_SIGNATURE.match(failure):
        return True
    return bool(_PY_MISSING.match(failure)) and not _PY_NONE.match(failure)


def judged(failures: list[str]) -> str:
    """A run that exited non-zero: failed, unless no test failed or each
    failure is only a name the base lacks."""
    if not failures or all(py_missing(f) for f in failures):
        return BROKEN
    return FAILED


def pytest_outcome(code: int, junit: str) -> str:
    """From pytest's exit code and JUnit XML report. A test body's failure is
    a `<failure>`; a setup or collection one is an `<error>`, and an exit code
    past 1 means the file did not import or ran nothing. A pass needs a test
    that ran, not one skipped."""
    try:
        report = ElementTree.fromstring(junit)
    except ElementTree.ParseError:  # none, or cut short by a kill
        return BROKEN
    if code == 0:
        ran = any(case.find("skipped") is None for case in report.iter("testcase"))
        return PASSED if ran else BROKEN
    if code != 1:
        return BROKEN
    return judged([f.get("message") or "" for f in report.iter("failure")])


def unittest_outcome(code: int, report: str) -> str:
    """From `UNITTEST`'s exit code and report. A pass needs a test that ran,
    and every named test found: one a decorator hid never ran, so a pass
    proves nothing for it (a failure of another still counts)."""
    try:
        done = json.loads(report)
    except ValueError:
        return BROKEN
    if not done.get("loaded"):
        return BROKEN
    if code == 0:
        return PASSED if done.get("ran") and not done.get("unmatched") else BROKEN
    return judged(done["failures"])


# One unittest file, run in a fresh interpreter from the base worktree so
# nothing of the head is imported: the tests named after it, if any, by the
# qualified name of the method each runs (the whole file when none matches).
# It reports each failure as `Type: message`, and how many tests ran and were
# not skipped, for `unittest_outcome` to judge the way pytest's are.
UNITTEST = """
import json, sys, unittest
from pathlib import Path
file, report, names = Path(sys.argv[1]).resolve(), sys.argv[2], set(sys.argv[3:])
failures = []
class Result(unittest.TextTestResult):
    def note(self, err):
        failures.append(f"{err[0].__name__}: {err[1]}")
    def addError(self, test, err):
        self.note(err); super().addError(test, err)
    def addFailure(self, test, err):
        self.note(err); super().addFailure(test, err)
    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.note(err)
        super().addSubTest(test, subtest, err)
top = file.parent
while (top / "__init__.py").exists():
    top = top.parent
loader = unittest.TestLoader()
suite = loader.discover(str(file.parent), pattern=file.name, top_level_dir=str(top))
def cases(suite):
    for test in suite:
        yield from cases(test) if isinstance(test, unittest.TestSuite) else [test]
def qualname(test):
    return getattr(getattr(type(test), test._testMethodName, None), "__qualname__", "")
chosen = [t for t in cases(suite) if qualname(t) in names]
unmatched = sorted(names - {qualname(t) for t in chosen}) if chosen else []
if chosen:
    suite = unittest.TestSuite(chosen)
elif names:
    print("no test here is one of those named: running the whole file")
if unmatched:
    print("named, but no test here runs it:", *unmatched)
loaded = not loader.errors and suite.countTestCases() > 0
print("\\n".join(loader.errors))
run = loaded and unittest.TextTestRunner(verbosity=2, resultclass=Result).run(suite)
ran = run.testsRun - len(run.skipped) if run else 0
done = {"loaded": loaded, "ran": ran, "unmatched": unmatched, "failures": failures}
Path(report).write_text(json.dumps(done))
sys.exit(0 if run and run.wasSuccessful() else 1)
"""

OUTCOMES = {"pytest": pytest_outcome, "unittest": unittest_outcome}


def command(t: Target, report: Path, uv: str) -> list[str]:
    """The command that runs `t`, writing its report to `report`. `uv run
    --frozen` installs the base's own dependencies from its lockfile, into the
    base worktree, and never rewrites the lockfile."""
    if t.runner == "pytest":
        selected = t.tests or (t.path,)
        pytest = ["pytest", *selected, "-p", "no:cacheprovider", f"--junitxml={report}"]
        return [uv, "run", "--frozen", *pytest]
    return [sys.executable, "-c", UNITTEST, t.path, str(report), *t.tests]


def call(argv: list[str], cwd: Path, env: dict[str, str]) -> int | None:
    """Run `argv`, then print its output; `None` when it timed out. It runs in
    a session of its own, so a timeout kills what it started too (a sandbox a
    test opened, say), not just the process itself. That session also keeps a
    Ctrl-C at the terminal from reaching it, so any other way out of the wait
    (an interrupt, CI's SIGTERM, any error) kills it too, and goes on out."""
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        out, _ = proc.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        kill(proc)
        out, _ = proc.communicate()
        print(out, f"timed out after {TIMEOUT}s", sep="\n", flush=True)
        return None
    except BaseException:
        kill(proc)
        raise
    print(out, flush=True)
    return proc.returncode


def kill(proc: subprocess.Popen[str]) -> None:
    """Kill `proc`'s whole process group, which may have exited already."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_target(t: Target, base: Path, scratch: Path, uv: str) -> str:
    """Run `t` inside the base worktree `base`; its report goes in `scratch`."""
    report = scratch / hashlib.sha1(str(t).encode()).hexdigest()
    print(f"$ {t}", flush=True)
    code = call(command(t, report, uv), base, dict(os.environ))
    if code is None:
        return FAILED
    text = report.read_text(encoding="utf-8") if report.is_file() else ""
    return OUTCOMES[t.runner](code, text)
