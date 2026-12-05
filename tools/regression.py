"""Whether a bug fix carries a test that fails without it.

A fix proves itself with a test that fails on the broken code and passes on
the fixed code. The gates check the second half; this checks the first. CI's
`regression` job and `make regression` run the same steps:

    python3.14 tools/regression.py plan --pr N --base REV   # is a test owed?
    python3.14 tools/regression.py run --base REV           # does one fail there?
    python3.14 tools/regression.py check --pr N             # both: make regression

`plan` reads what the pull request closes over REST (`gh api`), as the merge
queue does (`closing.owing`): the closing keywords of its description, its
title (which the merge commit repeats) and its commit messages. A test is owed
when an issue it closes is labelled `fix`, unless the description says why
none can, on a line of its own, in a few words:

    No regression test on base: the bug only shows against the real API.

An owed test needs a changed test file that names a target (`target`): none
is a refusal.

In CI it records what it judged on its check run, a notice titled
`regression reading` (`tools/regression_owed.py`, which also has what an
exception line is and which issues are fixes), and that it could not read
what the pull request closes when it could not. What a pull request closes
can change with no push (an edited description or title, `fix` put on an
issue), and no CI run follows an edit, so the merge queue reads the notice
back before it merges and re-runs this job when it no longer says what the
merge would close (`tools/merge_queue/owed.py`).

`run` judges the change, whatever its description says. It makes a worktree of
the base, lays every test file and fixture the change touched over it (as the
head commit has them; a deleted one is deleted) and runs each target there:
only the tests of it the change adds or changes, or the whole file when none
can be told apart (`tools/regression_names.py` has how they are found, and
`tools/regression_runners.py` how each is run and judged). It passes when at
least one target **fails** on the base. The worktree is removed when `run`
ends, however it ends.

`REV` is the base: in CI the merge commit's first parent, `HEAD^1`. `check`
without one takes where the branch left the pull request's base branch.

The project's tests run with `uv run --frozen pytest` in the base worktree,
which installs the base's own dependencies there; `--uv` names the `uv` to
use. Before any runs, `run` checks that it is there, and refuses the whole run,
naming it, when it is not.

`tools/regression_github.py` has how GitHub is asked, and how a failed call
is told apart: a number GitHub does not have, or no answer at all.

Pure but for `git`, `closed`, `record`, `narrowed`, `shown`, `lay_over`, `base_worktree`,
`uv_ready`, `on_base`, `plan`, `run` and `main`.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

if __package__:
    from tools.merge_queue import closing
    from tools.regression_github import NotThere, Unanswered, gh
    from tools.regression_names import changed_tests
    from tools.regression_owed import FIX, READING, UNREAD, excused, fixes, reading
    from tools.regression_runners import FAILED, PASSED, Target, run_target
else:  # run as a script: its own folder is on the path
    from merge_queue import closing
    from regression_github import NotThere, Unanswered, gh
    from regression_names import changed_tests
    from regression_owed import FIX, READING, UNREAD, excused, fixes, reading
    from regression_runners import FAILED, PASSED, Target, run_target

# How many commits GitHub lists per page, and how many pages it lists at most
# (250 commits).
PAGE, PAGES = 100, 3
TEST_NAME = re.compile(r"^test_.*\.py$")
# Which runner a test file's top-level folder runs it with. Both run from the root.
RUNNERS = {"tests": "pytest", "tools": "unittest"}
DEFAULT_UV = "uv"
# What `plan` tells the job: whether to run, and so whether to set the runner up.
OUTPUTS = ("owed",)

HOW = (
    "Write the test that reproduces the bug before the fix (a `test_*.py` under"
    " tests/ or tools/), so it fails on the base and passes with the fix;"
    " `make regression PR=<n>` runs this check locally. If no test can, say why"
    " on a line of its own in the description:"
    " `No regression test on base: <why, in a few words>`. Editing the"
    " description or the title starts no CI run, but the merge queue re-runs"
    " this job when what it closes has changed since it ran (`make mergeable`"
    " says when it would); re-run it yourself to see the verdict sooner."
)
JUDGED = (
    "cannot be judged on the base: it does not import there, runs no test,"
    " or fails only on a name the fix adds."
)


def laid(path: str) -> bool:
    """What is copied over the base: a test file (`test_*.py`, or anything
    under a `tests` directory, such as a `conftest.py`) or a file under a
    `fixtures` directory, which a test reads as data."""
    parts = PurePosixPath(path).parts
    return bool(TEST_NAME.search(parts[-1])) or bool({"tests", "fixtures"} & set(parts[:-1]))


def target(path: str) -> Target | None:
    """The target a test file names, if any: a helper names none."""
    folder = path.partition("/")[0]
    if folder not in RUNNERS or not TEST_NAME.search(PurePosixPath(path).name):
        return None
    return Target(RUNNERS[folder], path)


def targets(paths: list[str], exists: Callable[[str], bool]) -> list[Target]:
    """Every target the changed test files that the head still has name."""
    return sorted({t for p in paths if exists(p) and (t := target(p)) is not None})


def owed(fixed: list[int], body: str, found: list[Target]) -> list[str]:
    """`plan`'s refusal: a fix with no target and no exception."""
    if not fixed or excused(body) or found:
        return []
    numbers = ", ".join(f"#{n}" for n in fixed)
    return [f"it closes {numbers}, labelled `{FIX}`, and changes no test file.", HOW]


def verdict(results: dict[Target, str]) -> list[str]:
    """`run`'s refusal: no target failed on the base."""
    if any(outcome == FAILED for outcome in results.values()):
        return []
    lines = ["no changed test fails on the base, so none shows the bug."]
    if not results:
        lines = ["no changed test file names a target."]
    for t, outcome in sorted(results.items()):
        named = f"{t} ({', '.join(t.tests)})" if t.tests else str(t)
        lines.append(f"{named}: " + ("passes on the base." if outcome == PASSED else JUDGED))
    return [*lines, HOW]


def git(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        ("git", *argv), cwd=cwd, check=True, text=True, stdout=subprocess.PIPE
    ).stdout


def closed(pull: dict, repo: str) -> list[int]:
    """Every issue of `repo` a fix owes a test for if merging `pull` (REST's)
    closes it, read as the merge queue reads it (`closing.owing`), with the
    branch's commit messages read over REST a page at a time."""
    head = pull.get("head") or {}
    flat = {  # the fields of `github.from_rest` that `closing.closed` reads
        "number": pull.get("number"),
        "title": pull.get("title") or "",
        "body": pull.get("body") or "",
        "branch": head.get("ref") or "",
        "head_repo": (head.get("repo") or {}).get("full_name") or "",
    }
    messages: list[str] = []
    for page in range(1, PAGES + 1):
        found = gh(f"repos/{repo}/pulls/{flat['number']}/commits?per_page={PAGE}&page={page}")
        messages += [(c.get("commit") or {}).get("message") or "" for c in found]
        if len(found) < PAGE:
            break
    return closing.owing(flat, messages, repo)


def record(said: str) -> None:
    """In CI, leave `said` on the job's check run, where the queue reads it."""
    if os.environ.get("GITHUB_ACTIONS"):
        print(f"::notice title={READING}::{said}", flush=True)


def changed(head: Path, base: str) -> list[str]:
    """Every path the change touches, both ends of a rename."""
    return git(
        "-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", base, "HEAD", cwd=head
    ).splitlines()


def committed(head: Path) -> set[str]:
    """The head commit's files: what is laid over is the commit, not the tree."""
    return set(
        git(
            "-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", "HEAD", cwd=head
        ).splitlines()
    )


def narrowed(head: Path, base: str, t: Target) -> Target:
    """`t` cut down to the tests the change adds or changes, saying which, or
    left whole, saying why."""
    head_text, base_text = shown(head, "HEAD", t.path) or b"", shown(head, base, t.path)
    tests, why = changed_tests(
        t.runner,
        t.path,
        head_text.decode(errors="replace"),
        None if base_text is None else base_text.decode(errors="replace"),
    )
    lines = [f"{t}: judging the whole file: {why}."]
    if tests:
        lines = [f"{t}: judging the tests the change adds or changes:", *(f"  {n}" for n in tests)]
        lines += [f"  {why}."] if why else []
    print("\n".join(lines), flush=True)
    return t._replace(tests=tests)


def shown(head: Path, rev: str, path: str) -> bytes | None:
    """`path` as commit `rev` has it, or `None` when it has no such file."""
    done = subprocess.run(("git", "show", f"{rev}:{path}"), cwd=head, capture_output=True)
    return None if done.returncode else done.stdout


def lay_over(head: Path, worktree: Path, paths: list[str], present: set[str]) -> None:
    """Copy the head commit's version of each path over the base, deleting
    the ones the head no longer has."""
    for path in paths:
        dest = worktree / path
        if path in present:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(shown(head, "HEAD", path) or b"")
        elif dest.is_file():
            dest.unlink()


@contextmanager
def base_worktree(head: Path, base: str) -> Generator[Path]:
    """A worktree of `base` at a path of its own, removed on the way out, with
    the environment `uv run` made in it: no other run shares either."""
    git("worktree", "prune", cwd=head)  # registrations a killed run left behind
    path = Path(tempfile.mkdtemp(prefix="regression-base-"))
    try:
        git("worktree", "add", "--quiet", "--detach", str(path), base, cwd=head)
        yield path
    finally:
        subprocess.run(
            ("git", "worktree", "remove", "--force", str(path)),
            cwd=head,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        shutil.rmtree(path, ignore_errors=True)
        git("worktree", "prune", cwd=head)


def write_output(**values: bool) -> None:
    """The job's step outputs, when run in CI."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.writelines(f"{k}={str(v).lower()}\n" for k, v in values.items())


def plan(head: Path, pull: dict, repo: str, base: str) -> tuple[int, list[Target]]:
    """Exit code and the targets to run: none when nothing is owed."""
    body = pull.get("body") or ""
    try:
        fixed = fixes({n: gh(f"repos/{repo}/issues/{n}") for n in closed(pull, repo)})
    except LookupError as unread:
        why = f"what it closes cannot be read ({unread}): check each closing keyword's number."
        print("\n".join(["Refused:", why, HOW]))
        record(UNREAD)
        return 1, []
    except Unanswered as unread:
        print(f"Refused: what it closes cannot be read, so nothing is judged.\n{unread}")
        record(UNREAD)
        return 1, []
    said = reading(fixed, body)
    record(said)
    present = committed(head)
    found = targets(changed(head, base), present.__contains__)
    refused = owed(fixed, body, found)
    if refused:
        print("\n".join(["Refused:", *refused]))
        return 1, []
    if not fixed or excused(body):
        print(f"{said}: {excused(body)}" if fixed else f"{said}: nothing is owed.")
        found = []
    else:
        print(f"{said}; runs on the base:", *found, sep="\n  ")
    write_output(owed=bool(found))
    return 0, found


def on_base(head: Path, base: str, paths: list[str], found: list[Target], uv: str) -> dict:
    """Each target's outcome in a worktree of the base, the change's test
    files laid over it."""
    results: dict[Target, str] = {}
    with base_worktree(head, base) as tree, tempfile.TemporaryDirectory() as scratch:
        lay_over(head, tree, [p for p in paths if laid(p)], committed(head))
        for t in found:
            results[t] = run_target(t, tree, Path(scratch), uv)
            print(f"{t}: {results[t]} on the base", flush=True)
    return results


def uv_ready(uv: str) -> list[str]:
    """`run`'s refusal when there is no `uv` to run the project's tests with:
    each would otherwise "not import" on the base, which blames the test for
    the machine."""
    if shutil.which(uv):
        return []
    return [
        f"there is no `{uv}` to run the project's tests with, so none was run on the base.",
        "Install uv (README, Requirements), or pass the one to use with --uv.",
    ]


def run(head: Path, base: str, uv: str = DEFAULT_UV) -> int:
    """0 when a changed test fails on the base, 1 when none does. No `uv`
    refuses the whole run when a target needs it, before the base has a
    worktree."""
    paths = changed(head, base)
    found = [narrowed(head, base, t) for t in targets(paths, committed(head).__contains__)]
    if any(t.runner == "pytest" for t in found) and (unready := uv_ready(uv)):
        print("\n".join(["Refused:", *unready]))
        return 1
    results = on_base(head, base, paths, found, uv) if found else {}
    refused = verdict(results)
    print("\n".join(["Refused:", *refused]) if refused else "a changed test fails on the base.")
    return 1 if refused else 0


def pull_request(head: Path, repo: str, number: int) -> dict:
    """The pull request as GitHub has it now, noting a local head that differs."""
    pull = gh(f"repos/{repo}/pulls/{number}")
    here = git("rev-parse", "HEAD", cwd=head).strip()
    if not os.environ.get("GITHUB_ACTIONS") and pull["head"]["sha"] != here:
        print(
            f"note: #{number}'s head is {pull['head']['sha'][:12]}, this checkout is at"
            f" {here[:12]}: what is judged is this checkout."
        )
    return pull


def local_base(head: Path, pull: dict) -> str:
    """Where this branch left the pull request's base branch (fetched)."""
    ref = pull["base"]["ref"]
    git("fetch", "--quiet", "origin", ref, cwd=head)
    return git("merge-base", f"origin/{ref}", "HEAD", cwd=head).strip()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Does a bug fix's test fail on its base?")
    parser.add_argument("step", choices=("plan", "run", "check"))
    parser.add_argument("--pr", type=int, help="the pull request (plan, check)")
    parser.add_argument("--base", help="the base commit (default for check: the merge-base)")
    parser.add_argument(
        "--uv", default=DEFAULT_UV, help=f"the uv to run tests/ with ({DEFAULT_UV})"
    )
    args = parser.parse_args(argv)
    # A cancelled CI job is sent SIGTERM: exit through the `finally`s, so the
    # base worktree goes too.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    if args.step == "plan" and not (args.pr and args.base) or args.step == "run" and not args.base:
        parser.error("plan needs --pr and --base, run needs --base")
    if args.step == "check" and not (args.pr or args.base):
        parser.error("check needs --pr, --base, or both")
    head = Path(git("rev-parse", "--show-toplevel", cwd=Path.cwd()).strip())
    if git("status", "--porcelain", "--untracked-files=no", cwd=head).strip():
        print("note: uncommitted changes are not judged; the head commit is.")
    if args.step == "run" or not args.pr:
        return run(head, args.base, args.uv)
    try:
        repo = os.environ.get("GITHUB_REPOSITORY") or gh("repos/{owner}/{repo}")["full_name"]
        pull = pull_request(head, repo, args.pr)
    except (NotThere, Unanswered) as unread:
        print(f"Refused: the pull request cannot be read, so nothing is judged.\n{unread}")
        return 1
    base = args.base or local_base(head, pull)
    code, found = plan(head, pull, repo, base)
    if args.step == "plan" or code or not found:
        return code
    return run(head, base, args.uv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
