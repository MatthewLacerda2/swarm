"""`make queue` / `make mergeable`: the command line, the lock, the exit status.

    make queue PRS="12 14"               # these, label or not, until merged or handed back
    make queue ARGS=--watch              # the `queue`-labelled ones, for --for minutes
    make queue ARGS="--watch --dry-run"  # one read-only pass: what it would do
    make mergeable PR=12                 # may it merge now? read-only, no grace

Exit status, the most urgent thing to read about the run:

- **0** nothing to read: merged, or still in line (the `resume:` line restarts it);
- **1** something was handed back (`grep 'HANDED BACK'` the output);
- **3** GitHub, the network or this machine failed: nothing was decided, so run
  the same command again, once what the `stopped:` line names is fixed;
- **4** another queue holds this clone's lock: nothing was attempted;
- **5** GitHub or the remote refused the credentials (an expired token, a
  revoked key): renew them, then run it again; retrying would not help;
- **6** `main` changed the queue's own code and the run could not bring itself
  up to date (`update.py`): its `stopped:` line says why and gives the command,
  then run it again. A watch from a clean `main` checkout never ends so: it
  fast-forwards it and starts again from the new code, saying `updated:`.

`make mergeable` answers 0 when the pull request may merge now, 1 when not.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import IO

from tools.merge_queue import checks, github, judge, repo, talk, update
from tools.merge_queue.queue import Queue
from tools.merge_queue.state import LOCK, STATE, Held, Memory, acquire, adopt

LABEL = "queue"
# A watch takes new pull requests for this long by default. A background
# command in an agent session is stopped at two hours, and the watch must end
# on its own well before.
FOR_MINUTES = 70
CAP_MINUTES = 110
POLL_SECONDS = 30
HANDED_STATUS, DOWN_STATUS, LOCKED_STATUS, AUTH_STATUS, OLD_STATUS = 1, 3, 4, 5, 6
# `make` turns any failing recipe into its own status 2, so the status is also
# said in words, on the line before the last.
MEANING = {
    0: "nothing to read",
    HANDED_STATUS: "something was handed back",
    DOWN_STATUS: "GitHub, the network or this machine failed; see `stopped:`, then run it again",
    LOCKED_STATUS: "another queue holds the lock; nothing was attempted",
    AUTH_STATUS: "the credentials were refused; renew them, then run it again",
    OLD_STATUS: "`main` changed the queue's own code; run the command under `stopped:`, then"
    " run it again",
}


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="make queue", description=__doc__.split("\n\n")[0])
    parser.add_argument("prs", metavar="PR", type=int, nargs="*", help="pull requests to merge")
    parser.add_argument("--watch", action="store_true", help="take the labelled ones as they come")
    parser.add_argument(
        "--for",
        dest="watch_for",
        type=float,
        default=FOR_MINUTES,
        metavar="MINUTES",
        help=f"stop after this long (default {FOR_MINUTES})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="one pass that only reads (the queue's memory included, never written)",
    )
    parser.add_argument("--label", default=LABEL, help="the go-ahead label")
    parser.add_argument("--poll", type=float, default=POLL_SECONDS, help="seconds between passes")
    parser.add_argument("--mergeable", type=int, metavar="PR", help="judge one PR, read-only")
    parser.add_argument("--root", default=".", help="the checkout to work from")
    # What a watch started again from new code carries over (`update.py`): when
    # it ends, the lock's open file, and what it had handed back and still has.
    # The old code writes this command line and `main`'s new code reads it, so
    # these options stay accepted, with these meanings, in every later version.
    parser.add_argument("--until", type=float, help=argparse.SUPPRESS)
    parser.add_argument("--lock-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--handed", type=int, action="append", default=[], help=argparse.SUPPRESS)
    opts = parser.parse_args(argv)
    if opts.mergeable is not None and (opts.prs or opts.watch):
        parser.error("--mergeable judges one pull request on its own.")
    if opts.mergeable is None and opts.watch == bool(opts.prs):
        parser.error('name pull requests (PRS="a b") or pass --watch, not both or neither.')
    if not 0 < opts.watch_for <= CAP_MINUTES:
        parser.error(f"--for must be between 0 and {CAP_MINUTES} minutes.")
    opts.dry_run = opts.dry_run or opts.mergeable is not None
    return opts


def resume(opts: argparse.Namespace, queue: Queue | None) -> str:
    """The command that carries on where this run stopped; empty when nothing is left.

    A named run resumes every name whose turn is not over, not only those
    already in line, which is empty when GitHub fails on the first pass.
    """
    if opts.watch:
        return f'watch: resume: make queue ARGS="--watch --for {opts.watch_for:g}"'
    ended = queue.ended if queue is not None else set()
    left = [n for n in dict.fromkeys(opts.prs) if n not in ended]
    return f'queue: resume: make queue PRS="{" ".join(map(str, left))}"' if left else ""


def mergeable(hub: github.GitHub, clone: repo.Clone, judged: judge.Judge, number: int) -> int:
    """May `number` merge now? Every question the queue asks before it merges,
    with no grace for a run still to appear and nothing done about the answer."""
    pull = hub.pull(number)
    clone.fetch([pull["head"]])
    state, lines = judged.assess(pull, waited=float("inf"))
    if state == judge.CONFLICT:
        lines = [*lines, "The queue would rebase it onto `main` and wait for CI on the new head."]
    yes = state == judge.GREEN
    talk.say(f"mergeable #{number}: {'yes' if yes else 'no'}", *lines)
    return 0 if yes else HANDED_STATUS


def report(queue: Queue) -> None:
    """The run in three lines: merged, handed back, still in line."""
    would = "would be " if queue.dry else ""
    merged = ", ".join(f"#{n}" for n in queue.merged) or "none"
    handed = "; ".join(f"#{n} ({why})" for n, why in queue.handed.items()) or "none"
    waiting = "; ".join(f"#{n} ({why})" for n, why in sorted(queue.in_line.items())) or "none"
    talk.say(
        f"summary: {would}merged {merged}.",
        f"{would}handed back: {handed}",
        f"still in line: {waiting}",
    )


def memory_for(clone: repo.Clone, writes: bool) -> Memory:
    """The queue's memory: read always (a dry run sees the real clocks), written
    only by a run that may write."""
    return Memory(clone.common_dir() / STATE, read_only=not writes)


def run(opts: argparse.Namespace) -> tuple[int, str]:
    """The run's exit status, and its `resume:` line (empty when there is none)."""
    clone = repo.Clone(opts.root)
    writes = not opts.dry_run
    if opts.until is None:
        opts.until = time.monotonic() + opts.watch_for * 60
    try:
        held = lock(clone, opts) if writes else None
    except Held as busy:
        talk.say(str(busy))
        return LOCKED_STATUS, ""
    queue = None
    try:
        clone.code = repo.Code.loaded()
        hub = github.GitHub(clone.repository())
        clone.fetch([])
        required = checks.required(clone.ruleset())
        memory = memory_for(clone, writes)
        judged = judge.Judge(hub, clone, judge.MainGate(hub, clone, required, memory, opts.dry_run))
        if opts.mergeable is not None:
            return mergeable(hub, clone, judged, opts.mergeable), ""
        queue = Queue(opts, hub, clone, memory, judged)
        for number in opts.handed:  # before the watch started again from new code
            queue.handed.setdefault(number, "handed back before the watch started again")
        queue.watch() if opts.watch else queue.named(opts.prs)
    except talk.AuthFailed as refused:
        talk.say(f"stopped: {refused}", "The credentials were refused; renew them first.")
        return AUTH_STATUS, stopped(opts, queue)
    except repo.OldCode as old:
        try:
            return old_code(opts, clone, queue, old, held)
        except talk.MachineDown as down:  # the git of the self-update: the disk, the memory
            return machine_down(opts, queue, down)
    except (talk.Unreachable, talk.MachineDown) as down:
        return machine_down(opts, queue, down)
    except (talk.Refused, ValueError) as answer:
        if opts.mergeable is not None:
            talk.say(f"mergeable #{opts.mergeable}: no", str(answer))
            return HANDED_STATUS, ""
        talk.say(f"stopped: {answer}", "Nothing was decided past this point.")
        return DOWN_STATUS, stopped(opts, queue)
    report(queue)
    last = "" if opts.dry_run else resume(opts, queue)
    return (HANDED_STATUS if queue.handed else 0), last


def lock(clone: repo.Clone, opts: argparse.Namespace) -> IO[str]:
    """The clone's lock, held until the process ends: taken, or the one a watch
    started again from new code kept open."""
    path = clone.common_dir() / LOCK
    return adopt(opts.lock_fd, path) if opts.lock_fd is not None else acquire(path)


def machine_down(opts: argparse.Namespace, queue: Queue | None, down: Exception) -> tuple[int, str]:
    talk.say(f"stopped: {down}", "Nothing was decided past this point; run it again.")
    return DOWN_STATUS, stopped(opts, queue)


def old_code(
    opts: argparse.Namespace,
    clone: repo.Clone,
    queue: Queue | None,
    old: repo.OldCode,
    held: IO[str] | None,
) -> tuple[int, str]:
    """`main` changed the queue's own code. A watch whose checkout may move
    brings it up to `main` and starts again from the new code ([`start_again`]);
    any other run stops, saying why and the command that does it by hand."""
    blocked = update.blocker(opts, clone.main)
    if blocked is None and held is not None:  # a watch that writes always holds the lock
        was, failed = update.bring_up(clone.main)
        if not failed:
            return start_again(opts, clone, queue, old, held, was)
        blocked = f"{failed}: clear what it names", update.pull_command()
    why, command = blocked or ("it holds no lock", update.pull_command())
    talk.say(
        f"stopped: {old}",
        f"It did not bring itself up to date: {why}.",
        f"Run `{command}`, then run it again.",
    )
    return OLD_STATUS, stopped(opts, queue)


def start_again(
    opts: argparse.Namespace,
    clone: repo.Clone,
    queue: Queue | None,
    old: repo.OldCode,
    held: IO[str],
    was: str,
) -> tuple[int, str]:
    """Say so in one line, and start the same watch again from the code its
    checkout now holds. Returns only when the interpreter could not be started."""
    names = ", ".join(f"`{path}`" for path in old.changed)
    left = round(max(opts.until - time.monotonic(), 0) / 60, 1)
    talk.say(
        f"updated: `{repo.BASE}` changed the queue's own code ({names}): {repo.CODE_ROOT}"
        f" fast-forwarded {was[:7]}..{clone.main[:7]}, and the watch starts again from it"
        f" ({left:g} min left)."
    )
    try:
        update.restart(carried(opts, queue, held), held)
    except OSError as error:
        talk.say(
            f"stopped: the watch could not start again: {error}",
            f"{repo.CODE_ROOT} holds `{repo.BASE}`'s code now: run its `resume:` line.",
        )
    return OLD_STATUS, stopped(opts, queue)


def carried(opts: argparse.Namespace, queue: Queue | None, held: IO[str]) -> list[str]:
    """The command line of the same watch started again: its end, its lock and
    what it has handed back carried over, its `--for` kept for the `resume:` line.
    A pull request that merges later leaves the hand-backs (`Queue.land`)."""
    still = queue.handed if queue is not None else dict.fromkeys(opts.handed)
    argv = [
        *("--watch", "--for", f"{opts.watch_for:g}", "--label", opts.label),
        *("--poll", f"{opts.poll:g}", "--root", str(Path(opts.root).resolve())),
        *("--until", repr(opts.until), "--lock-fd", str(held.fileno())),
    ]
    return [*argv, *(arg for number in still for arg in ("--handed", str(number)))]


def stopped(opts: argparse.Namespace, queue: Queue | None) -> str:
    """The report and the `resume:` line of a run that stopped on a failure: a
    run that stopped before its first pass resumes as it was started."""
    if queue is not None:
        report(queue)
    return "" if opts.dry_run else resume(opts, queue)


def main(argv: list[str] | None = None) -> int:
    opts = parse(sys.argv[1:] if argv is None else argv)
    status, last = run(opts)
    meaning = MEANING[status]
    if opts.mergeable is not None and status in (0, HANDED_STATUS):
        meaning = "it may merge now" if status == 0 else "it may not merge now"
    talk.say(f"exit {status}: {meaning}.")
    if last:
        print(last, flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
