"""A watch that finds `main` changed the queue's own code brings itself up to date.

`repo.Clone.hold_code` stops a run whose code is older than `main`'s, so that
the queue never judges with the old rules. A watch is a background command
nobody looks at, though, and a batch that adds modules changes the queue's code
(`tools/review_triggers.py`) with most merges: stopping there left every pull
request labelled `queue` waiting until somebody noticed, pulled and started it
again. So a watch does it itself, where that moves nobody's work: it
fast-forwards the checkout its code was loaded from ([`repo.CODE_ROOT`]) to the
`main` it fetched, and starts itself again from the new code, in the same
process ([`restart`]): the lock stays held and the watch ends when it would have.

The checkout is moved only when it is on `main`, has no change to a tracked file,
and is behind the fetched `main` by a fast-forward ([`blocker`]). Anything else
is somebody's work, and the run stops: its `stopped:` line says what changed,
why it did not update itself, and the command that does it. A dry run and `make
mergeable` only read, and a run of named pull requests ends by itself: those
stop the same way, every time.
"""

from __future__ import annotations

import os
import sys
from argparse import Namespace
from typing import IO, NoReturn

from tools.merge_queue import repo, talk

# The interpreter's argument that names the module, and the module itself.
MODULE = ("-m", "tools.merge_queue")


def pull_command() -> str:
    return f"git -C {repo.CODE_ROOT} pull --ff-only origin {repo.BASE}"


def blocker(opts: Namespace, main: str) -> tuple[str, str] | None:
    """Why this run may not bring its checkout up to `main`, and the command that
    does it by hand; `None` when it may. The checkout's state is asked first, so
    a worktree on its own branch is told to rebase whatever the run."""
    if fixed := checkout(main):
        return fixed
    if opts.mergeable is not None:
        return "`make mergeable` only reads, so it leaves the checkout as it is", pull_command()
    if opts.dry_run:
        return "a dry run only reads, so it leaves the checkout as it is", pull_command()
    if not opts.watch:
        return "a run of named pull requests does not update itself", pull_command()
    return None


def checkout(main: str) -> tuple[str, str] | None:
    """Why [`repo.CODE_ROOT`] is not a clean `main` that `main` is a fast-forward
    of, and the command that fixes it; `None` when it is."""
    root = repo.CODE_ROOT
    rebase = f"git -C {root} rebase {repo.UPSTREAM}"
    on = talk.git("symbolic-ref", "--quiet", "--short", "HEAD", cwd=str(root)).stdout.strip()
    status = talk.git("status", "--porcelain", "--untracked-files=no", cwd=str(root))
    if status.returncode != 0 or status.stdout.strip():  # first: git rebases no dirty tree
        return (
            f"{root} has changes to files git tracks, somebody's work: commit or stash them",
            pull_command() if on == repo.BASE else rebase,
        )
    if on != repo.BASE:
        where = f"on `{on}`" if on else "on a detached HEAD"
        return f"{root} is {where}, not `{repo.BASE}`", rebase
    behind = talk.git("merge-base", "--is-ancestor", "HEAD", main, cwd=str(root))
    if behind.returncode != 0:
        return f"{root}'s `{repo.BASE}` is not behind {main[:7]} by a fast-forward", rebase
    return None


def bring_up(main: str) -> tuple[str, str]:
    """Fast-forward [`repo.CODE_ROOT`] to `main`: where it was, and why not when
    it could not be (an untracked file the merge would overwrite, say)."""
    root = str(repo.CODE_ROOT)
    was = talk.git("rev-parse", "HEAD", cwd=root).stdout.strip()
    done = talk.git("merge", "--ff-only", "--quiet", main, cwd=root)
    if done.returncode != 0:
        return was, f"the fast-forward of {root} failed: {(done.stderr or done.stdout).strip()}"
    return was, ""


def restart(argv: list[str], lock: IO[str]) -> NoReturn:
    """Start the queue again in this process, from the code now on disk, with
    `argv`. The lock's file is left open across it, so the lock is never free
    (`state.adopt`). Raises `OSError` when the interpreter cannot be started."""
    os.set_inheritable(lock.fileno(), True)
    flags = interpreter_flags(sys.orig_argv)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, *flags, *MODULE, *argv])


def interpreter_flags(orig_argv: list[str]) -> list[str]:
    """The interpreter's own options this process was started with (`-I`, `-X`
    ...), so the new code runs as the old did."""
    for at in range(1, len(orig_argv) - 1):
        if tuple(orig_argv[at : at + 2]) == MODULE:
            return orig_argv[1:at]
    return []
