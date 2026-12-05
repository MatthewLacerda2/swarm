"""The runs a data library's README.md is part of: every agent of a run given the library
with `--data` was told it, and a run resumes only with what its agents were told
(README.md, *Known limits*). So `task-swarm library check --write` changes it only once
no run that can still resume was given the library, or the user says one never will be.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from . import config

FINISHED = ("done", "done_with_gaps", "done_unverified", "failed")  # a run that won't resume


def waiting_runs(root: Path) -> list[tuple[str, str]]:
    """The runs on this machine given the library at `root` that can still resume, each
    with its status: each one's agents were given its README.md as it was then."""
    found = []
    for folder in sorted(config.RUNS_ROOT.iterdir()) if config.RUNS_ROOT.is_dir() else []:
        db = folder / "run.db"
        if not db.is_file():
            continue
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            try:
                meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            finally:
                conn.close()
        except sqlite3.Error:
            # It may be a run cut off mid-write: whether it uses this library is unknown.
            found.append((folder.name, "its run.db can't be read"))
            continue
        data_dir = json.loads(meta.get("config", "{}")).get("data_dir") or ""
        status = json.loads(meta.get("status", '"new"'))
        if data_dir and Path(data_dir).resolve() == root and status not in FINISHED:
            found.append((folder.name, status))
    return found


def held(root: Path, never_resume: tuple[str, ...]) -> str | None:
    """Why the library's README.md may not change now, if a run that can still resume was given it."""
    waiting = [(run, status) for run, status in waiting_runs(root) if run not in never_resume]
    if not waiting:
        return None
    names = ", ".join(f"{run} ({status})" for run, status in waiting)
    flags = " ".join(f"--never-resume {run}" for run, _ in waiting)
    return (
        f"README.md: not written, because it is part of what every agent was told in {names}, "
        "and a run resumes only with what its agents were told. Resume each to the end first; "
        f"or, for a run that will never be resumed, say so with {flags}. Nothing was written."
    )
