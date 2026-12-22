"""Writing a data library's lists of tables (`swarm library check --write`): each
file whole, the user's bytes around the list kept, and never under a run that can still
resume.

Every agent of a run given a folder with `--data` was told that folder's README.md, and
a run resumed with another text loses its agents' thinking (README.md, *Known limits*). So a
README.md is not changed while a run that has not finished was given its folder, the
library or one of its source folders, unless the user says, run by run and each time,
that the run will never be resumed (`--never-resume RUN`).

Reading another run's database leaves its folder byte for byte as it was: a closed one
is opened immutable, and one with a write-ahead log beside it (open, or cut off) is
opened read-only, which writes nothing a log does not already hold.
"""

from __future__ import annotations

import errno
import json
import os
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import config, library
from .orchestrator import FINISHED  # the statuses `run` and `resume` will not run again


@dataclass(frozen=True)
class Waiting:
    """A run that can still resume; `data_dir` is None when its database can't be read."""

    run: str
    status: str
    data_dir: Path | None


def _meta(db: Path) -> dict[str, str]:
    """The run's meta table, without writing in its folder. Raises sqlite3.Error."""
    wal = db.with_name(db.name + "-wal").exists()
    uri = db.resolve().as_uri() + ("?mode=ro" if wal else "?mode=ro&immutable=1")
    conn = sqlite3.connect(uri, uri=True)
    try:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()


def waiting_runs() -> list[Waiting]:
    """The runs on this machine that can still resume, each with the folder it was given."""
    found = []
    for folder in sorted(config.RUNS_ROOT.iterdir()) if config.RUNS_ROOT.is_dir() else []:
        db = folder / "run.db"
        if not db.is_file():
            continue
        try:
            meta = _meta(db)
        except sqlite3.Error:
            # It may be a run cut off mid-write: which folder it was given is unknown.
            found.append(Waiting(folder.name, "its run.db can't be read", None))
            continue
        status = json.loads(meta.get("status", '"new"'))
        data_dir = json.loads(meta.get("config", "{}")).get("data_dir") or ""
        if data_dir and status not in FINISHED:
            found.append(Waiting(folder.name, status, Path(data_dir).resolve()))
    return found


def held(root: Path, changing: list[Path], never_resume: tuple[str, ...]) -> list[str]:
    """Why the README.md files in `changing` may not be written now: a run that can still
    resume was told one of them, or `never_resume` names a run that is not such a run."""
    folders = {path.parent.resolve() for path in changing}
    waiting = [w for w in waiting_runs() if w.data_dir is None or w.data_dir.is_relative_to(root)]
    problems = [
        f"--never-resume {run}: no run of that name that can still resume was given this "
        "library; check the name (`swarm list`)"
        for run in never_resume
        if run not in {w.run for w in waiting}
    ]
    holding = [
        w
        for w in waiting
        if changing and w.run not in never_resume and (w.data_dir is None or w.data_dir in folders)
    ]
    if holding:
        names = ", ".join(f"{w.run} ({w.status})" for w in holding)
        flags = " ".join(f"--never-resume {w.run}" for w in holding)
        problems.append(
            f"Not written: a README.md that would change is part of what every agent was told "
            f"in {names}, and a run resumed with another text loses its agents' thinking. Resume each "
            f"to the end first; or, for a run that will never be resumed, say so with {flags}."
        )
    return problems


def _link(tmp: Path, target: Path) -> None:
    """`tmp` becomes `target` only if nothing is at `target`. A hard link refuses anything
    there, a dangling symlink too, at the moment it is made, where a rename would replace
    it. On a file system without hard links (exFAT), it is a rename after a look."""
    try:
        os.link(tmp, target)
    except OSError as e:
        if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP):
            raise
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, "already there", str(target)) from None
        os.rename(tmp, target)
        return
    tmp.unlink()


def _write(path: Path, text: str, new: bool = False) -> None:
    """Whole or not at all, into the file a symlink names, keeping the file's mode. A
    temporary file a power cut left beside it is removed by the next write. `new`: only
    where nothing is, not even a symlink; FileExistsError, and nothing written, otherwise."""
    target = path if new else path.resolve()
    for stale in target.parent.glob(f".{target.name}.*.writing"):
        stale.unlink(missing_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.writing")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if new:
            _link(tmp, target)
        else:
            if target.exists():
                os.chmod(tmp, target.stat().st_mode & 0o7777)
            os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    folder = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def write(
    root: Path, never_resume: tuple[str, ...] = (), out: Callable[[str], None] = print
) -> list[str]:
    """Write every list that is out of date, once the rest of the check passes; what is
    still wrong."""
    tables, problems = library.survey(root)
    if problems:
        return problems + [
            "Nothing was written: the lists are written once the rest of the check passes."
        ]
    wanted, problems = library.lists(root, tables)
    changing = [path for path, (now, text) in wanted.items() if now != text]
    if refused := held(root, changing, never_resume):
        return [*problems, *refused, "Nothing was written."]
    for path in changing:
        _write(path, wanted[path][1])
        out(f"wrote {path.relative_to(root).as_posix()}")
    return problems


def main(folder: str, write_lists: bool, never_resume: tuple[str, ...] = ()) -> int:
    root = Path(folder).resolve()
    if not root.is_dir():
        raise SystemExit(f"{folder} is not a folder")
    if never_resume and not write_lists:
        raise SystemExit("--never-resume goes with --write: without it nothing is written")
    problems = write(root, never_resume) if write_lists else library.check(root)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    tables, _ = library.survey(root)
    sources = len({t.source for t in tables})
    print(
        f"library: {library.count(len(tables), 'table')} from {library.count(sources, 'source')}; "
        "every card passes and every list is up to date"
    )
    return 0
