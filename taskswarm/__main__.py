"""task-swarm run | resume | status | plan | transcript | list | library"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import config

if TYPE_CHECKING:
    from .run import Run


def _apply(cfg: config.RunConfig, overrides: list[str] | None) -> None:
    for kv in overrides or []:
        key, _, value = kv.partition("=")
        if not hasattr(cfg, key) or key == "run_id":
            raise SystemExit(f"unknown setting {key!r}; see RunConfig in taskswarm/config.py")
        current = getattr(cfg, key)
        setattr(
            cfg,
            key,
            value.lower() in ("1", "true", "yes")
            if isinstance(current, bool)
            else type(current)(value),
        )


def _check_host() -> None:
    """Stop before a run starts on a host where its sandboxes could resolve no name."""
    from .confinement import dns_problem

    if problem := dns_problem():
        raise SystemExit(f"No run can start on this machine: {problem}")


def _execute(run: Run) -> int:
    from . import library, orchestrator, readme, status

    try:
        if run.cfg.data_dir and (warning := library.warning(Path(run.cfg.data_dir))):
            print(warning, flush=True)
        asyncio.run(orchestrator.execute(run))
    except KeyboardInterrupt:
        run.db.set_meta("status", "interrupted")
        readme.write(run)
        print(f"\ninterrupted; continue with: task-swarm resume {run.cfg.run_id}")
        return 130
    print()
    print(status.render(run.cfg.run_id))
    return 0 if run.db.get_meta("status") in ("done", "done_with_gaps") else 1


def cmd_run(args: argparse.Namespace) -> int:
    from . import llm
    from . import run as runmod

    if args.file:
        task = Path(args.file).read_text().strip()
    elif args.task:
        task = " ".join(args.task).strip()
    else:
        raise SystemExit("give the task as text or with --file")
    if not task:
        raise SystemExit("the task is empty")
    _check_host()
    run_id = args.id or time.strftime("%Y%m%d-%H%M%S")
    cfg = config.RunConfig(run_id=run_id)
    if (cfg.run_dir / "run.db").exists():
        raise SystemExit(
            f"run {run_id} already exists; continue it with `task-swarm resume {run_id}`"
        )
    for role, name in (
        ("plan_model", args.planner),
        ("lead_model", args.lead),
        ("worker_model", args.worker),
    ):
        if name is not None:
            setattr(cfg, role, config.resolve_model(name))
    if args.data:
        cfg.data_dir = str(Path(args.data).resolve())
    if args.budget is not None:
        cfg.scale_caps(max(1.0, args.budget / cfg.run_budget))  # the caps grow with the budget
        cfg.run_budget = args.budget
    _apply(cfg, args.set)
    run = runmod.open_run(cfg, llm.AnthropicLLM(config.read_api_key()), task)
    if args.plan:
        from . import plan

        try:
            given = json.loads(Path(args.plan).read_text())
        except (OSError, ValueError) as e:
            given = f"can't read it as JSON: {e}"
        ok, text = plan.give(run, given) if not isinstance(given, str) else (False, given)
        if not ok:
            run.db.conn.close()
            runmod.delete_run(cfg)
            raise SystemExit(
                f"The plan in {args.plan} can't be used, so the run did not start.\n{text}"
            )
    print(f"run {run_id} in {cfg.run_dir}")
    planner = cfg.plan_model if cfg.planner_fits() else "none (the lead plans)"
    if args.plan:
        planner = f"none (the plan was given: {args.plan})"
    print(f"  planner {planner}, lead {cfg.lead_model}, workers {cfg.worker_model}", flush=True)
    print(
        f"  budget US$ {cfg.run_budget:.2f} (hard stop {cfg.hard_stop:.2f}); caps: lead {cfg.lead_budget:.2f}, "
        f"each worker or reviewer {cfg.agent_budget:.2f}, each task with its sub-team {cfg.task_budget:.2f}"
    )
    return _execute(run)


def cmd_resume(args: argparse.Namespace) -> int:
    from . import llm
    from . import run as runmod
    from .db import DB

    cfg = config.RunConfig(run_id=args.run_id)
    if not (cfg.run_dir / "run.db").exists():
        raise SystemExit(f"no run {args.run_id} under {config.RUNS_ROOT}")
    _check_host()
    # The run's own settings, read and changed before it opens: no model is called yet.
    db = DB(cfg.run_dir / "run.db")
    stored = db.get_meta("config")
    if stored is None:
        raise SystemExit(f"no run {args.run_id}")
    cfg = config.RunConfig.from_dict(stored)
    if args.budget is not None or args.set:
        if args.budget is not None:
            cfg.scale_caps(max(1.0, args.budget / cfg.run_budget))
            cfg.run_budget = args.budget
        _apply(cfg, args.set)
        if problems := cfg.problems():
            raise SystemExit("This run can't continue:\n" + "\n".join(f"- {p}" for p in problems))
        db.set_meta("config", cfg.to_dict())
    db.conn.close()
    run = runmod.open_run(cfg, llm.AnthropicLLM(config.read_api_key()))
    return _execute(run)


def cmd_status(args: argparse.Namespace) -> int:
    from . import status

    print(status.render(args.run_id))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    from . import status

    print(json.dumps(status.first_plan(args.run_id), indent=2, ensure_ascii=False))
    return 0


def cmd_transcript(args: argparse.Namespace) -> int:
    from . import status

    print(status.transcript(args.run_id, args.agent))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    import sqlite3

    if not config.RUNS_ROOT.exists():
        return 0
    for d in sorted(config.RUNS_ROOT.iterdir()):
        if (d / "run.db").exists():
            db = sqlite3.connect(f"file:{d / 'run.db'}?mode=ro", uri=True)
            meta = dict(
                db.execute("SELECT key, value FROM meta WHERE key IN ('status', 'task')").fetchall()
            )
            task = " ".join(json.loads(meta.get("task", '""')).split())[:70]
            print(f"{d.name:<24} {json.loads(meta.get('status', '"?"')):<16} {task}")
    return 0


def cmd_library(args: argparse.Namespace) -> int:
    from . import library_write

    return library_write.main(args.folder, args.write, tuple(args.never_resume))


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        # A name read off the disk in another encoding (a Latin-1 folder) is printed with
        # its bytes escaped, never a reason for a command or a run to stop.
        sys.stdout.reconfigure(errors="backslashreplace")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser(prog="task-swarm")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run", help="give the team a task and run it to the end")
    p.add_argument("task", nargs="*", help="the task, as text")
    p.add_argument("--file", help="read the task from a file")
    p.add_argument("--id", help="name of the run (default: date and time)")
    p.add_argument(
        "--budget",
        type=float,
        help="run budget in US$ (default 2.00); the per-agent caps grow with it",
    )
    models = "haiku, sonnet, opus, fable or a full model id"
    p.add_argument(
        "--planner", metavar="MODEL", help=f"who drafts the plan: {models}, or none (default opus)"
    )
    p.add_argument(
        "--lead",
        metavar="MODEL",
        help=f"who owns the plan and writes the deliverable: {models} (default haiku)",
    )
    p.add_argument(
        "--worker",
        metavar="MODEL",
        help=f"who does and reviews the tasks: {models} (default haiku). "
        "No one hands work to a stronger model than its own",
    )
    p.add_argument(
        "--data", metavar="DIR", help="a folder of yours every agent can read at /task/data"
    )
    p.add_argument(
        "--plan",
        metavar="FILE",
        help="start from your own plan (JSON: goal, done_when, collections, "
        "tasks) instead of having one drafted; see `task-swarm plan`",
    )
    p.add_argument(
        "--set",
        nargs="*",
        metavar="KEY=VALUE",
        help="override a RunConfig value, e.g. max_parallel=2",
    )
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("resume", help="continue a run that was interrupted, paused or stalled")
    p.add_argument("run_id")
    p.add_argument("--budget", type=float, help="new run budget in US$")
    p.add_argument("--set", nargs="*", metavar="KEY=VALUE")
    p.set_defaults(func=cmd_resume)

    p = sub.add_parser("status", help="where a run stands")
    p.add_argument("run_id")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser(
        "plan", help="print the plan a run started from, as JSON that `run --plan` accepts"
    )
    p.add_argument("run_id")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("transcript", help="one agent's conversation, readable")
    p.add_argument("run_id")
    p.add_argument("agent", help="lead, a task id, <task>.review1, final.review1")
    p.set_defaults(func=cmd_transcript)

    p = sub.add_parser("list", help="runs on this machine")
    p.set_defaults(func=cmd_list)

    from . import library

    p = sub.add_parser("library", help="a data library: a folder of data for --data")
    actions = p.add_subparsers(dest="action", required=True)
    p = actions.add_parser(
        "check",
        help="list every way a library breaks its convention; --write writes its lists of tables",
        description=library.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("folder", help="the library: the folder you give runs with --data")
    p.add_argument(
        "--write",
        action="store_true",
        help="also write the lists of tables (README.md, data/<source>/README.md), "
        "once the rest of the check passes",
    )
    p.add_argument(
        "--never-resume",
        action="append",
        default=[],
        metavar="RUN",
        help="with --write: RUN, given this library and not finished, will never be resumed, "
        "so its README.md may change. Once per run; it changes nothing in the run",
    )
    p.set_defaults(func=cmd_library)
    from . import library_draft  # imports no pyarrow until a draft is made

    p = actions.add_parser(
        "draft",
        help="draft a table's card from its Parquet files; you fill in the rest",
        description=library_draft.__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("folder", help="a table's folder; with a TABLE or --all, the library")
    p.add_argument("table", nargs="?", help="data/<source>/<table>, in the library")
    p.add_argument("--write", action="store_true", help="write it as README.md, where none is")
    p.add_argument("--all", action="store_true", help="every table of the library without a card")
    p.set_defaults(func=lambda a: library_draft.main(a.folder, a.table, a.write, a.all))

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
