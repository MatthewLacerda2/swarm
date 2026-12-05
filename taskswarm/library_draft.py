"""Drafting a table's card from the table's own files: `task-swarm library draft`.

A card (`task-swarm library check --help`) has nine fields. Two are read from a table's
Parquet files: `files` and `columns`. The others only a person knows, so the draft leaves
each of them as `<fill in: ...>`, which `library check` refuses: a drafted card can't
pass as a finished one. When a column holds dates (a date or timestamp column, or text
written YYYY-MM or YYYY-MM-DD), the `period` placeholder holds their span and the column's
name, for a person to confirm: the first such column may not be the one that says what
period the rows cover. Below the card, a line says how many rows and files it read.

  task-swarm library draft FOLDER                  print the card of any folder
  task-swarm library draft --write LIBRARY TABLE   write it as LIBRARY/TABLE/README.md,
                                                   TABLE being data/<source>/<table>
  task-swarm library draft --all [--write] LIBRARY every data/<source>/<table>/ without
                                                   a card

A card is written only where `library check LIBRARY` reads it as one, so writing names
the library: a library's README.md and data/<source>/README.md hold its lists of tables,
which agents read, and which folder is the library no name on the disk can tell.

`--write` writes a README.md only where there is none, not even a symlink: one that
exists is never written over, card or not. Each is written whole or not at all, and none
in a folder a run that can still resume was given with `--data`: its agents were told
the folder has no README.md (`task-swarm library check --help`, on runs that resume).

It reads Parquet with pyarrow, the tool's `parquet` extra; nothing else in the tool
imports it.
"""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from . import library

if TYPE_CHECKING:
    import pyarrow as pa

    from .library_write import Waiting

INSTALL = (
    "`library draft` reads Parquet files with pyarrow, which is not installed. It is the "
    "tool's `parquet` extra: `uv sync --extra parquet` in the tool's folder, or "
    "`pip install 'task-swarm[parquet]'`."
)
LISTED = 3  # up to this many files at the top of the folder are named; more, a pattern
GLOB = ",[]*?"  # what a name in `files` can't hold: the card reads it as a list or a pattern
TEXT_DATE = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")  # YYYY alone is too often a code


class NoParquet(Exception):
    """A folder with no Parquet file to draft a card from."""


def fill(what: str) -> str:
    return f"{library.TO_FILL} {what}>"


def holds(name: str) -> bool:
    """Whether a card can hold `name` as it is: `parse_card` reads its lines with
    `splitlines()` and strips each value, and the card is written as UTF-8. A name read
    off the disk in another encoding, or holding any line break, is not written as it is."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return bool(name) and name.strip() == name and name.splitlines() == [name]


@dataclass
class Draft:
    """What the draft read from a table's files, and the card it makes of it."""

    files: list[str]
    columns: list[str]
    count: int = 1  # how many files
    rows: int = 0
    period: str = ""
    period_from: str = ""
    partial: list[str] = field(default_factory=list)  # columns only some files have

    def card(self, source: str, derived: bool) -> str:
        source = source if holds(source) else "<source>"
        own = (
            f"[{fill('a source it is built from')}, {fill('another')}]"
            if derived
            else fill(f"who publishes {source}")
        )
        lesson = "lessons/<name>.md" if derived else f"lessons/{source}.md"
        column = f"the column `{self.period_from}`" if holds(self.period_from) else "a column"
        files = self.files[0] if len(self.files) == 1 else f"[{', '.join(self.files)}]"
        values = {
            "source": own,
            "row": fill("what one row is"),
            "place": fill("the place it covers"),
            # A suggestion, never a value: the first column of dates may be a birth date,
            # and 1900-01-01 or 9999-12-31 may stand for "unknown"; a period that passed
            # unseen would reach agents as a fact about the table.
            "period": fill(f"confirm {self.period}, from {column}")
            if self.period
            else fill("the period it covers, `<date> to <date>`"),
            "files": files,
            "columns": f"[{', '.join(self.columns)}]"
            if all(holds(c) and "," not in c for c in self.columns)
            else fill("the columns: a name in the files can't stand in a card as it is"),
            "made_by": fill("who made the table, and when"),
            "checked": fill("how it was checked"),
            "lesson": fill(f"{lesson}, or none"),
        }
        assert tuple(values) == library.FIELDS
        lines = ["---", *(f"{k}: {v}" for k, v in values.items()), "---", ""]
        rows = f"{self.rows:,} row" + "s" * (self.rows != 1)
        files = f" in {library.count(self.count, 'file')}" if self.count > 1 else ""
        lines.append(f"Drafted by `task-swarm library draft` from its files: {rows}{files}.")
        if self.partial:
            lines.append(f"Only some of the files have {', '.join(self.partial)}.")
        return "\n".join(lines) + "\n"


def _parquet(folder: Path) -> list[Path]:
    """The table's Parquet files, hidden ones and those in hidden folders left out."""
    return sorted(
        p
        for p in folder.rglob("*.parquet")
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts)
    )


def _files(folder: Path, found: list[Path]) -> list[str]:
    """`files` as the card writes it: the names, or a pattern that matches them all."""
    names = [p.relative_to(folder).as_posix() for p in found]
    if any("/" in name for name in names):
        return ["**/*.parquet"]
    if len(names) > LISTED or any(set(name) & set(GLOB) or not holds(name) for name in names):
        return ["*.parquet"]  # a name the card would read as a list or a pattern
    return names


def _day(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str) and TEXT_DATE.fullmatch(value) and library._days(value):
        return value
    return None


def _bounds(paths: list[Path], name: str) -> tuple[Any, Any] | None:
    """The least and the greatest value of a column across the files, from each row
    group's statistics where it has them, else read one row group's column at a time."""
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    low = high = None
    for path in paths:
        with open(path, "rb") as f:  # opened here: pyarrow takes no name it can't encode
            handle = pq.ParquetFile(f)
            meta = handle.metadata
            index = {meta.schema.column(j).path: j for j in range(meta.num_columns)}
            for g in range(meta.num_row_groups) if name in index else ():
                stats = meta.row_group(g).column(index[name]).statistics
                if stats is not None and stats.has_min_max:
                    pair = (stats.min, stats.max)
                else:
                    column = handle.read_row_group(g, columns=[name]).column(name)
                    found = pc.call_function("min_max", [column])
                    pair = (found["min"].as_py(), found["max"].as_py())
                if pair[0] is None or pair[1] is None:
                    continue
                low = pair[0] if low is None or pair[0] < low else low
                high = pair[1] if high is None or pair[1] > high else high
    return None if low is None else (low, high)


def _period(paths: list[Path], fields: list[pa.Field]) -> tuple[str, str]:
    """The span of the first column that holds dates, and its name; empty when none does."""
    import pyarrow as pa

    dated = [f for f in fields if pa.types.is_date(f.type) or pa.types.is_timestamp(f.type)]
    text = [f for f in fields if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)]
    for column in [*dated, *text]:
        try:
            bounds = _bounds(paths, column.name)
            first, last = (_day(v) for v in bounds) if bounds else (None, None)
        except Exception:
            # Values that can't be dates (a year past 9999, a nanosecond Python can't
            # hold, two columns of one name, files that disagree) cost only the period.
            continue
        if first is None or last is None or len(first) != len(last):
            continue
        return (first if first == last else f"{first} to {last}"), column.name
    return "", ""


def read(folder: Path) -> Draft:
    """What a draft takes from the folder's Parquet files. Raises NoParquet for a folder
    with none, and whatever pyarrow raises for a file it can't read."""
    import pyarrow.parquet as pq

    paths = _parquet(folder)
    if not paths:
        raise NoParquet("no Parquet file in it; a card is drafted from a table's Parquet files")
    schemas, rows = [], 0
    for path in paths:
        with open(path, "rb") as f:  # opened here: pyarrow takes no name it can't encode
            handle = pq.ParquetFile(f)
            schemas.append(handle.schema_arrow)
            rows += handle.metadata.num_rows
    fields: dict[str, pa.Field] = {}
    for schema in schemas:
        fields |= {f.name: f for f in schema if f.name not in fields}
    some = [name for name in fields if not all(name in s.names for s in schemas)]
    partial = [f"`{name}`" for name in some if holds(name)]
    period, period_from = _period(paths, list(fields.values()))
    # A table split into folders named key=value (Hive's way) has a column `key` more
    # for whoever reads it as one table, as DuckDB and pyarrow do.
    folders = [part for p in paths for part in p.relative_to(folder).parts[:-1]]
    keys = [part.partition("=")[0] for part in folders if "=" in part]
    columns = [*fields, *dict.fromkeys(k for k in keys if k and k not in fields)]
    return Draft(_files(folder, paths), columns, len(paths), rows, period, period_from, partial)


def _has_card(folder: Path) -> bool:
    """Its README.md opens as a card does; whether the card passes is `check`'s to say."""
    try:
        with open(folder / "README.md", encoding="utf-8", errors="replace") as f:
            return f.readline().removeprefix("\ufeff").strip() == "---"
    except OSError:  # none, or not a file it can read: drafting says which
        return False


def _held(folder: Path, waiting: list[Waiting]) -> str | None:
    """Why no README.md may appear in `folder` now: a run that can still resume was given
    that very folder with `--data`, and its agents were told it has no README.md."""
    holding = [w for w in waiting if w.data_dir is None or w.data_dir == folder.resolve()]
    if not holding:
        return None
    names = ", ".join(f"{w.run} ({w.status})" for w in holding)
    return (
        f"not written: {names} can still resume, and was given this folder (or can't be read "
        "to say which), and a run resumes only with what its agents were told; resume it to "
        "the end first, or print the draft and write the file yourself"
    )


def _one(folder: Path, label: str, write: list[Waiting] | None) -> tuple[bool, str]:
    """A table folder drafted: (True, the card or what was written), or (False, why not).
    `write` is None to print the card, else the runs that can still resume."""
    from . import library_write  # here, not at the top: it imports the orchestrator

    readme = folder / "README.md"
    there = (
        f"{label}/README.md: already there, and a draft never writes over one; "
        f"`task-swarm library draft {shlex.quote(str(folder))}` prints the card to put at its head"
    )
    if write is not None and os.path.lexists(readme):
        return False, there
    if write is not None and (held := _held(folder, write)):
        return False, f"{label}/README.md: {held}"
    try:
        found = read(folder)
    except NoParquet as e:
        return False, f"{label}/: {e}"
    except Exception as e:  # one table's files never stop the others'
        return False, f"{label}/: a Parquet file in it can't be read: {type(e).__name__}: {e}"
    card = found.card(folder.parent.name, folder.parent.name == library.DERIVED)
    if write is None:
        return True, card
    try:
        library_write._write(readme, card, new=True)
    except FileExistsError:
        return False, there
    except OSError as e:  # a folder it may not write in, a full disk: this table only
        return False, f"{label}/README.md: not written: {e.strerror or e}"
    return True, f"wrote {label}/README.md"


def _tables(root: Path) -> list[Path]:
    """Every data/<source>/<table>/ folder of a library, in name order."""
    sources = [s for s in library._entries(root / "data") if s.is_dir()]
    return [t for s in sources for t in library._entries(s) if t.is_dir()]


def _table(root: Path, table: str) -> Path:
    """LIBRARY/TABLE, where TABLE is data/<source>/<table> within it."""
    parts = PurePosixPath(table).parts
    if len(parts) != 3 or parts[0] != "data" or any(library.hidden(p) for p in parts):
        raise SystemExit(
            f"{table}: a table is named in its library as data/<source>/<table>, the one place "
            "`library check` reads a card: a library's README.md and data/<source>/README.md "
            "hold its lists of tables, which agents read"
        )
    if not (root / "data").is_dir() or not (root / table).is_dir():
        raise SystemExit(f"{root / table} is not a folder of a library's data/")
    return root / table


def main(folder: str, table: str | None, write: bool, every: bool) -> int:
    try:
        import pyarrow.parquet  # noqa: F401  (only to know it is there)
    except ImportError:
        raise SystemExit(INSTALL) from None
    from . import library_write

    # Kept as given, not resolved: a table folder that is a link keeps its place, as it
    # does for `library check`.
    root = Path(os.path.abspath(folder))
    if not root.is_dir():
        raise SystemExit(f"{folder} is not a folder")
    if every and table:
        raise SystemExit("--all drafts every table of the library: name no table with it")
    if write and not every and not table:
        # Where a card is read depends on where the library's root is, which only the
        # user can say: a folder's place on the disk, or the names above it, can't.
        raise SystemExit(
            "--write names the library and the table, so the card goes where `library check "
            "LIBRARY` reads it: `task-swarm library draft --write LIBRARY data/<source>/<table>`, "
            "or every table without a card with `--all --write LIBRARY`. Without --write the "
            "draft of any folder is printed."
        )
    waiting = library_write.waiting_runs() if write else None
    if not every:
        label = table.rstrip("/") if table else folder.rstrip("/") or "/"
        ok, text = _one(_table(root, table) if table else root, label, waiting)
        print(text, end="" if ok and not write else "\n")
        return 0 if ok else 1
    if not (root / "data").is_dir():
        raise SystemExit(
            f"{folder}: no data/ folder; --all drafts each data/<source>/<table>/ of a library"
        )
    done, carded, problems = 0, 0, 0
    for each in _tables(root):
        label = each.relative_to(root).as_posix()
        if _has_card(each):
            carded += 1
            continue
        ok, text = _one(each, label, waiting)
        done, problems = done + ok, problems + (not ok)
        print(text if write or not ok else f"==> {label}/README.md <==\n{text}")
    print(
        f"{'wrote' if write else 'drafted'} {library.count(done, 'card')}; "
        f"{library.count(carded, 'table')} already {'has' if carded == 1 else 'have'} one; "
        f"{library.count(problems, 'table')} not drafted"
    )
    return 1 if problems else 0
