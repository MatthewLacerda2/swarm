"""The data library: a folder of earlier work given to runs with `--data`, laid out so
that an agent can say "if we have it, it is right here", check one place, and be right.

`task-swarm library check DIR` lists every way DIR breaks the convention below, and
fails if there is one. With `--write` it also writes the lists of tables, once every card
passes. It writes nothing else: it never moves, renames or deletes a file.

Layout (paths are relative to the library, which a run sees at /task/data):

  README.md                 yours, and given to every agent of a run. The list of
                            tables in it is generated, between two marker lines; the
                            rest of the file is yours. Without the markers, `--write`
                            adds the list at the end.
  data/<source>/<table>/    one table: its files, and a README.md that opens with a card
  data/derived/<table>/     a table built from several sources
  data/<source>/README.md   generated: the list of that source's tables
  lessons/<source>.md       what is true of a source; lessons/<subject>.md, what studies
                            found

Anything else at the top of the library (runs/, for one) is not checked.

Names of sources, tables and lessons are lower-case letters, digits and hyphens, in
English; a source keeps the name people know it by (`receita-cnpj`, `novo-caged`). Place
and period are card fields, never part of a name.

The card is the first lines of a table's README.md, between two `---` lines, one
`field: value` per line; the prose about the table goes below it.

  ---
  source: Novo CAGED (Ministry of Labour)
  row: one month x occupation group (2 digits)
  place: Brazil
  period: 2021-01 to 2026-09
  files: caged.parquet
  columns: [period, cbo2, admissions, dismissals]
  made_by: a run's worker, 2026-11-20
  checked: totals match the ministry's published yearly totals
  lesson: lessons/novo-caged.md
  ---

- Every field is there, and no other. A list is written `[a, b]`.
- `source`: who publishes it. Under data/derived/, the list of its sources, two or more.
- `period`: a date, or `<date> to <date>`; a date is YYYY, YYYY-MM or YYYY-MM-DD.
- `files`: the table's files, relative to its folder: one name, or a list. `*` matches
  any part of a name and `**` any folders, for a table split by year. Each one matches a
  file, and together they are one format: Parquet, or CSV for a small table people open
  by hand.
- `columns`: the table's columns.
- `lesson`: `lessons/<source>.md` with the table's own source folder name (any lesson
  for a derived table), or `none`. A lesson it names exists.

The list in README.md gives each table one line: its folder, what one row is, its place
and period. When that would make README.md longer than what agents are given of it
(`DATA_README_CHARS` in taskswarm/config.py), README.md lists the sources instead, and
each data/<source>/README.md lists its tables, as it always does.

A run that is paused resumes only with the README.md it started with (README.md, *Known
limits*): `--write` while none is waiting to resume.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from . import config

FIELDS = ("source", "row", "place", "period", "files", "columns", "made_by", "checked", "lesson")
LISTS = ("files", "columns")  # one value is a list of one; `source` is a list under derived/
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_DATE = r"\d{4}(?:-\d{2}(?:-\d{2})?)?"
PERIOD = re.compile(rf"{_DATE}(?: to {_DATE})?")
FORMATS = (".parquet", ".csv")
DERIVED = "derived"
NO_LESSON = "none"
BEGIN = "<!-- library: generated from the cards by `task-swarm library check --write` -->"
END = "<!-- library: end of the generated list -->"
COMMAND = "task-swarm library check --write"

# What agents read at the head of each list. A proposal: the user decides the wording.
HEAD = (
    "Every table in this library, one line each: its folder, what one row is, the place and "
    "the period it covers. If a table is not in this list, the library does not have it."
)
HEAD_SOURCES = (
    "Every source in this library, one line each. data/<source>/README.md lists that source's "
    "tables, one line each: its folder, what one row is, the place and the period it covers. "
    "If a table is not in its source's list, the library does not have it. Tables built from "
    "several sources are under data/derived/."
)
HEAD_SOURCE = (
    "Every table in `data/{source}/`, one line each: its folder, what one row is, the place "
    "and the period it covers. If a table is not in this list, it is not in this folder."
)
CARD = (
    "A table's README.md opens with a card ({fields}): read it before you use the table. "
    "What is known about a source is in the lesson its card names."
)

Card = dict[str, str | list[str]]


@dataclass(frozen=True)
class Table:
    """One table: `path` is data/<source>/<table>, relative to the library."""

    path: str
    source: str
    card: Card


def parse_card(text: str) -> tuple[Card, list[str]]:
    """The card at the top of a table's README.md, and what is wrong with its form."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, [
            "does not open with a card: `---`, then one `field: value` per line, then `---`"
        ]
    end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if end is None:
        return {}, ["its card has no closing `---` line"]
    card: Card = {}
    problems = []
    for line in filter(str.strip, lines[1:end]):
        key, colon, value = (part.strip() for part in line.partition(":"))
        if not colon or key not in FIELDS:
            problems.append(
                f"card line {line.strip()!r} is not `field: value` with a field of the card"
            )
        elif key in card:
            problems.append(f"`{key}` is in the card twice")
        elif value.startswith("[") and value.endswith("]"):
            card[key] = [item.strip() for item in value[1:-1].split(",")]
        else:
            card[key] = value
    for field in FIELDS:
        value = card.get(field)
        if value is None:
            problems.append(f"the card has no `{field}`")
        elif not value or (isinstance(value, list) and "" in value):
            problems.append(f"`{field}` is empty: say what it is")
    return card, problems


def _as_list(value: str | list[str]) -> list[str]:
    return value if isinstance(value, list) else [value]


def _form(source: str, card: Card) -> list[str]:
    """What is wrong with the card's values that the folder they sit in can't tell."""
    problems = []
    for field in FIELDS:
        if isinstance(card[field], list) and field not in (*LISTS, "source"):
            problems.append(f"`{field}` is one line of text, not a list")
    if source == DERIVED and len(_as_list(card["source"])) < 2:
        problems.append(
            "`source` of a derived table is the list of its sources, two or more: "
            "a table from one source goes in data/<source>/"
        )
    elif source != DERIVED and isinstance(card["source"], list):
        problems.append("`source` is one source: a table built from several goes in data/derived/")
    if not PERIOD.fullmatch(str(card["period"])):
        problems.append(
            f"`period` is {card['period']!r}: write a date or `<date> to <date>`, "
            "a date being YYYY, YYYY-MM or YYYY-MM-DD"
        )
    return problems


def _lesson(root: Path, source: str, lesson: str) -> list[str]:
    if lesson == NO_LESSON:
        return []
    own = f"lessons/{source}.md"
    if source != DERIVED and lesson != own:
        return [f"`lesson` is {lesson!r}: a table's lesson is its source's, {own}, or `none`"]
    stem = lesson.removeprefix("lessons/").removesuffix(".md")
    if not (lesson.startswith("lessons/") and lesson.endswith(".md") and NAME.fullmatch(stem)):
        return [f"`lesson` is {lesson!r}: write lessons/<name>.md, or `none`"]
    if not (root / lesson).is_file():
        return [f"`lesson` names {lesson}, which does not exist: write it, or say `none`"]
    return []


def _files(folder: Path, patterns: list[str]) -> list[str]:
    problems: list[str] = []
    formats: set[str] = set()
    for pattern in patterns:
        if pattern.startswith("/") or ".." in PurePosixPath(pattern).parts:
            problems.append(f"`files` names {pattern!r}: name it relative to the table's folder")
            continue
        found = [p for p in folder.glob(pattern) if p.is_file() and p.name != "README.md"]
        if not found:
            problems.append(f"`files` names {pattern!r}, and no file in the folder matches it")
        formats |= {p.suffix.lower() for p in found}
    if len(formats) > 1 or formats - set(FORMATS):
        problems.append(
            f"its files are {', '.join(sorted(formats))}: a table is one format, "
            "Parquet, or CSV for a small table people open by hand"
        )
    return problems


def _entries(folder: Path) -> list[Path]:
    """What a folder holds, hidden files left out, in name order."""
    return sorted(p for p in folder.iterdir() if not p.name.startswith("."))


def _name(rel: str, name: str, what: str) -> list[str]:
    if NAME.fullmatch(name):
        return []
    return [f"{rel}: a {what}'s name is lower-case letters, digits and hyphens, in English"]


def _table(root: Path, source: str, folder: Path) -> tuple[Table | None, list[str]]:
    rel = folder.relative_to(root).as_posix()
    problems = _name(rel, folder.name, "table")
    readme = folder / "README.md"
    if not readme.is_file():
        return None, [*problems, f"{rel}/: no README.md, which opens with the table's card"]
    card, form = parse_card(readme.read_text(errors="replace"))
    if not form:
        form = [
            *_form(source, card),
            *(_lesson(root, source, card["lesson"]) if isinstance(card["lesson"], str) else []),
            *_files(folder, _as_list(card["files"])),
        ]
    problems += [f"{rel}/README.md: {p}" for p in form]
    return (None if problems else Table(rel, source, card)), problems


def survey(root: Path) -> tuple[list[Table], list[str]]:
    """Every table whose folder and card pass, and what is wrong with the others."""
    data = root / "data"
    if not data.is_dir():
        return [], [
            f"{root}: no data/ folder; a library keeps each table in data/<source>/<table>/"
        ]
    tables: list[Table] = []
    problems: list[str] = []
    for source in _entries(data):
        rel = source.relative_to(root).as_posix()
        if not source.is_dir():
            problems.append(f"{rel}: data/ holds only source folders, data/<source>/<table>/")
            continue
        problems += _name(rel, source.name, "source")
        if not any(p.is_dir() for p in _entries(source)):
            problems.append(f"{rel}/: no table in it; a source folder holds data/<source>/<table>/")
        for folder in _entries(source):
            if folder.name == "README.md" and folder.is_file():
                continue
            if not folder.is_dir():
                problems.append(
                    f"{folder.relative_to(root).as_posix()}: a file belongs in its table's folder"
                )
                continue
            table, found = _table(root, source.name, folder)
            tables += [table] if table else []
            problems += found
    lessons = root / "lessons"
    for lesson in _entries(lessons) if lessons.is_dir() else []:
        if not (lesson.is_file() and lesson.suffix == ".md" and NAME.fullmatch(lesson.stem)):
            problems.append(
                f"lessons/{lesson.name}: a lesson is lessons/<name>.md, the name in lower-case letters, digits and hyphens"
            )
    return tables, problems


def _count(n: int, thing: str) -> str:
    return f"{n} {thing}" + "s" * (n != 1)


def _line(table: Table) -> str:
    card = table.card
    built = f"; built from {', '.join(_as_list(card['source']))}" if table.source == DERIVED else ""
    return f"- `{table.path}/`: {card['row']}; {card['place']}; {card['period']}{built}"


def _block(head: str, lines: list[str]) -> str:
    card = CARD.format(fields=", ".join(FIELDS))
    return "\n".join([BEGIN, "", "## Tables", "", f"{head} {card}", "", *lines, "", END])


def _place(text: str | None, block: str) -> str | None:
    """`text` with `block` where its generated list is, or added at its end; None when the
    marker lines are not one of each, in order."""
    if not text or not text.strip():
        return block + "\n"
    lines = text.splitlines()
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if not begins and not ends:
        return text.rstrip() + "\n\n" + block + "\n"
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        return None
    return "\n".join([*lines[: begins[0]], block, *lines[ends[0] + 1 :]]) + "\n"


def _read(path: Path) -> str | None:
    return path.read_text(errors="replace") if path.is_file() else None


def lists(root: Path, tables: list[Table]) -> tuple[dict[Path, str], list[str]]:
    """What each README.md that holds a list should say, and what stops one being written."""
    sources: dict[str, list[Table]] = {}
    for table in sorted(tables, key=lambda t: t.path):
        sources.setdefault(table.source, []).append(table)
    wanted: dict[Path, str | None] = {}
    for source, own in sources.items():
        path = root / "data" / source / "README.md"
        wanted[path] = _place(
            _read(path), _block(HEAD_SOURCE.format(source=source), [_line(t) for t in own])
        )
    top = root / "README.md"
    every = [_line(t) for t in sorted(tables, key=lambda t: t.path)]
    text = _place(_read(top), _block(HEAD, every))
    limit = config.DATA_README_CHARS
    problems = []
    if text and len(text.strip()) > limit:
        by_source = [f"- `data/{s}/`: {_count(len(own), 'table')}" for s, own in sources.items()]
        text = _place(_read(top), _block(HEAD_SOURCES, by_source))
        if text and len(text.strip()) > limit:
            problems.append(
                f"README.md: {len(text.strip()):,} characters with only the sources listed, and agents "
                f"are given the first {limit:,}: shorten the text around the list"
            )
    wanted[top] = text
    for path, want in wanted.items():
        if want is None:
            problems.append(
                f"{path.relative_to(root).as_posix()}: its marker lines are not one of each in order; "
                f"keep one {BEGIN!r} and one {END!r} after it, or neither"
            )
    return {p: t for p, t in wanted.items() if t is not None}, problems


def check(root: Path) -> list[str]:
    """Every way the library at `root` breaks the convention. Reads only."""
    tables, problems = survey(root)
    if problems:
        return problems
    wanted, problems = lists(root, tables)
    return problems + [
        f"{path.relative_to(root).as_posix()}: its list of tables is not what the cards say; "
        f"`{COMMAND} {root}` writes it"
        for path, text in wanted.items()
        if _read(path) != text
    ]


def _write(path: Path, text: str) -> None:
    """Whole or not at all: a cut-off README would be given to every agent."""
    tmp = path.with_name(f".{path.name}.writing")
    tmp.write_text(text)
    os.replace(tmp, path)


def write(root: Path, out: Callable[[str], None] = print) -> list[str]:
    """Write every list that is out of date, once every card passes; what is still wrong."""
    tables, problems = survey(root)
    if problems:
        return problems + ["Nothing was written: the lists are written once every card passes."]
    wanted, problems = lists(root, tables)
    for path, text in wanted.items():
        if _read(path) != text:
            _write(path, text)
            out(f"wrote {path.relative_to(root).as_posix()}")
    return problems


def main(folder: str, write_lists: bool) -> int:
    root = Path(folder).resolve()
    if not root.is_dir():
        raise SystemExit(f"{folder} is not a folder")
    problems = write(root) if write_lists else check(root)
    for problem in problems:
        print(problem)
    if problems:
        return 1
    tables, _ = survey(root)
    sources = len({t.source for t in tables})
    print(
        f"library: {_count(len(tables), 'table')} from {_count(sources, 'source')}; "
        "every card passes and every list is up to date"
    )
    return 0
