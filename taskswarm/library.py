"""The data library: a folder of data given to runs with `--data`, laid out so that an
agent can say "if we have it, it is right here", check one place, and be right.

A library holds data and what is true of its sources, never what a study concluded from
them: a conclusion can be wrong, it biases the next team, and a team handed an answer
stops looking. Earlier runs' folders, their reports and the lessons of a subject are kept
outside the library, in a folder no run is given.

`task-swarm library check DIR` lists every way DIR breaks the convention below, and
fails if there is one. With `--write` it also writes the lists of tables, once every card
passes. It writes nothing else: it never moves, renames or deletes a file. A run started
or resumed with `--data` on a library that fails the check prints the first problems and
starts all the same; a folder with no data/ in it is not a library and is not checked.

Layout (paths are relative to the library, which a run sees at /task/data):

  README.md                 yours, and given to every agent of a run. The list of
                            tables in it is generated, between two marker lines; the
                            rest of the file is yours. Without the markers, `--write`
                            adds the list at the end.
  data/<source>/<table>/    one table: its files, and a README.md that opens with a card
  data/derived/<table>/     a table built from several sources
  data/<source>/README.md   generated: the list of that source's tables
  lessons/<source>.md       what is true of the source in data/<source>/: its fields, its
                            traps, where it blocks

Nothing else is in a library. Anything else at its top (runs/, for one) is a problem, and
so is a lesson named for no source folder in data/: the lesson of a subject, or what a
study found, goes outside the library.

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

- Every field is there, and no other. Every value is one line of text, except three
  lists: `files` and `columns`, `a, b` or `[a, b]`, and the `source` of a derived table.
- `source`: who publishes it. Under data/derived/, the list of its sources, two or more,
  written `[a, b]`.
- `period`: a date, or `<date> to <date>` with the first not after the second; a date is
  YYYY, YYYY-MM or YYYY-MM-DD, and a real one.
- `files`: the table's files, relative to its folder: one name, or a list. `*` matches
  any part of a name and `**` any folders, for a table split by year. Each one matches a
  file, and together they are one format: Parquet, or CSV for a small table people open
  by hand.
- `columns`: the table's columns.
- `lesson`: `lessons/<source>.md` with the table's own source folder name (the lesson
  of any source for a derived table), or `none`. A lesson it names exists.
- No value holds `<fill in: ...>`, what `task-swarm library draft` leaves for a person.
  It drafts a card from a table's Parquet files (`files` and `columns`, and a `period` to
  confirm when a column holds dates); see `task-swarm library draft --help`.

The list in README.md gives each table one line: its folder, what one row is, its place
and period. When that would make README.md longer than what agents are given of it
(`DATA_README_CHARS` in taskswarm/config.py), README.md lists the sources instead, and
each data/<source>/README.md lists its tables, as it always does.

The README.md files are read as UTF-8, and one that is not is left alone. What `--write`
writes keeps the rest of the file as it was: its bytes, its line endings, its mode, and
the file a symlink points to.

A run that has not finished resumes only with the README.md it started with (README.md,
*Known limits*), so `--write` writes nothing while a run that can still resume was given
the folder of a README.md it would change (the library, or one source folder), and names
the runs. `--never-resume RUN` says that run will never be resumed, for this one
invocation; it changes nothing in the run. Writing is in taskswarm/library_write.py.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePosixPath

from . import config

FIELDS = ("source", "row", "place", "period", "files", "columns", "made_by", "checked", "lesson")
LISTS = ("files", "columns")  # brackets or not; `source` is a list only in brackets
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
DATE = re.compile(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")
FORMATS = (".parquet", ".csv")
DERIVED = "derived"
NO_LESSON = "none"
TOP = ("README.md", "data", "lessons")  # all a library holds, hidden files aside
BEGIN = "<!-- library: generated from the cards by `task-swarm library check --write` -->"
END = "<!-- library: end of the generated list -->"
COMMAND = "task-swarm library check --write"
TO_FILL = "<fill in:"  # what a drafted card (library_draft.py) leaves for a person to write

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
    lines = text.removeprefix("\ufeff").splitlines()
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
        elif key in LISTS or (key == "source" and value.startswith("[") and value.endswith("]")):
            inner = value[1:-1] if value.startswith("[") and value.endswith("]") else value
            card[key] = [item.strip() for item in inner.split(",")]
        else:
            card[key] = value
    for field in FIELDS:
        value = card.get(field)
        if value is None:
            problems.append(f"the card has no `{field}`")
        elif not value or (isinstance(value, list) and "" in value):
            problems.append(f"`{field}` is empty: say what it is")
        elif any(TO_FILL in item for item in _as_list(value)):
            problems.append(f"`{field}` is still the draft's `{TO_FILL} ...>`: say what it is")
    return card, problems


def _as_list(value: str | list[str]) -> list[str]:
    return value if isinstance(value, list) else [value]


def _form(source: str, card: Card) -> list[str]:
    """What is wrong with the card's values that the folder they sit in can't tell."""
    problems = []
    if source == DERIVED and len(_as_list(card["source"])) < 2:
        problems.append(
            "`source` of a derived table is the list of its sources, two or more: "
            "a table from one source goes in data/<source>/"
        )
    elif source != DERIVED and isinstance(card["source"], list):
        problems.append("`source` is one source: a table built from several goes in data/derived/")
    if not _period(str(card["period"])):
        problems.append(
            f"`period` is {card['period']!r}: write a date or `<date> to <date>`, the first "
            "not after the second, a date being a real YYYY, YYYY-MM or YYYY-MM-DD"
        )
    return problems


def _days(text: str) -> tuple[date, date] | None:
    """The first and the last day `text` covers, if it is a date of the card's three forms."""
    found = DATE.fullmatch(text)
    if not found:
        return None
    year, month, day = (int(part) if part else None for part in found.groups())
    try:
        first = date(year or 0, month or 1, day or 1)
        last_month = month or 12
        last = date(first.year, last_month, day or calendar.monthrange(first.year, last_month)[1])
    except ValueError:
        return None
    return first, last


def _period(text: str) -> bool:
    """A date, or `<date> to <date>` with the second not ending before the first begins."""
    ends = [_days(part) for part in text.split(" to ")]
    start, end = ends[0], ends[-1]
    return len(ends) <= 2 and start is not None and end is not None and start[0] <= end[1]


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
        parts = PurePosixPath(pattern).parts
        if pattern.startswith("/") or ".." in parts or not parts or parts == (".",):
            problems.append(
                f"`files` names {pattern!r}: name the files, relative to the table's folder"
            )
            continue
        try:
            matched = list(folder.glob(pattern))
        except ValueError:
            matched = []
        found = [
            p
            for p in matched
            if p.is_file()
            and p.name != "README.md"
            and not any(hidden(part) for part in p.relative_to(folder).parts)
        ]
        if not found:
            problems.append(f"`files` names {pattern!r}, and no file in the folder matches it")
        formats |= {p.suffix.lower() for p in found}
    if len(formats) > 1 or formats - set(FORMATS):
        problems.append(
            f"its files are {', '.join(sorted(formats))}: a table is one format, "
            "Parquet, or CSV for a small table people open by hand"
        )
    return problems


def hidden(name: str) -> bool:
    """A name the check never reads, nor a table's files: a hidden file or folder."""
    return name.startswith(".")


def _entries(folder: Path) -> list[Path]:
    """What a folder holds, hidden files left out, in name order."""
    return sorted(p for p in folder.iterdir() if not hidden(p.name))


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
    return tables, problems + _lessons(root) + _top(root)


def _lessons(root: Path) -> list[str]:
    """What is wrong with lessons/: each lesson is one source's, named for its folder."""
    lessons = root / "lessons"
    if not lessons.is_dir():
        return [] if not lessons.exists() else ["lessons: a folder, of lessons/<source>.md"]
    sources = {p.name for p in _entries(root / "data") if p.is_dir() and p.name != DERIVED}
    problems = []
    for lesson in _entries(lessons):
        if not (lesson.is_file() and lesson.suffix == ".md" and NAME.fullmatch(lesson.stem)):
            problems.append(
                f"lessons/{lesson.name}: a lesson is lessons/<source>.md, the name in lower-case letters, digits and hyphens"
            )
        elif lesson.stem not in sources:
            problems.append(
                f"lessons/{lesson.name}: no data/{lesson.stem}/, so it is not a source's lesson. "
                "Name it for the source folder it describes; if it is about a subject or says "
                "what a study found, keep it outside the library, where no run is given it"
            )
    return problems


def _top(root: Path) -> list[str]:
    """Anything at the top of the library but its README.md, data/ and lessons/."""
    return [
        f"{entry.name}{'/' * entry.is_dir()}: a library holds only README.md, data/ and "
        "lessons/. A table goes in data/<source>/<table>/; what earlier runs left or "
        "concluded is kept outside the library, where no run is given it"
        for entry in _entries(root)
        if entry.name not in TOP
    ]


def count(n: int, thing: str) -> str:
    return f"{n} {thing}" + "s" * (n != 1)


def _line(table: Table) -> str:
    card = table.card
    built = f"; built from {', '.join(_as_list(card['source']))}" if table.source == DERIVED else ""
    return f"- `{table.path}/`: {card['row']}; {card['place']}; {card['period']}{built}"


def _block(head: str, lines: list[str]) -> str:
    card = CARD.format(fields=", ".join(FIELDS))
    return "\n".join([BEGIN, "", "## Tables", "", f"{head} {card}", "", *lines, "", END])


def _place(text: str | None, block: str) -> str | None:
    """`text` with `block` where its generated list is, or added at its end, every other
    byte as it was; None when the marker lines are not one of each, in order."""
    if not text or not text.strip():
        return block + "\n"
    nl = "\r\n" if "\r\n" in text else "\n"
    block = block.replace("\n", nl)
    lines = text.splitlines(keepends=True)
    bom = "\ufeff" if lines[0].startswith("\ufeff") else ""  # kept, and not part of a marker
    lines[0] = lines[0].removeprefix(bom)
    begins = [i for i, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.strip() == END]
    if not begins and not ends:
        return text + ("" if text.endswith(nl) else nl) + nl + block + nl
    if len(begins) != 1 or len(ends) != 1 or ends[0] < begins[0]:
        return None
    return bom + "".join(lines[: begins[0]]) + block + nl + "".join(lines[ends[0] + 1 :])


def _read(path: Path) -> str | None:
    """The file's text as it is on disk, line endings kept; None when there is no file.
    A file that is not UTF-8 raises UnicodeDecodeError: it is never decoded and written
    back, which would lose what did not decode."""
    if not path.is_file():
        return None
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _seen(text: str) -> int:
    """How long `text` is as agents are given it: read with newlines translated, stripped
    (prompts._data_section)."""
    return len(text.replace("\r\n", "\n").replace("\r", "\n").strip())


Change = tuple[str | None, str]  # a README.md's text now (None: no file), and what it should be


def _change(root: Path, path: Path, block: str, problems: list[str]) -> Change | None:
    rel = path.relative_to(root).as_posix()
    if path.exists() and not path.is_file():
        problems.append(f"{rel}: not a file, so it is left as it is; the list goes in a file")
        return None
    try:
        now = _read(path)
    except UnicodeDecodeError:
        problems.append(f"{rel}: not UTF-8 text, so it is left as it is; save it as UTF-8")
        return None
    text = _place(now, block)
    if text is None:
        problems.append(
            f"{rel}: its marker lines are not one of each in order, so it is left as it is; "
            f"keep one {BEGIN!r} and one {END!r} after it, or neither"
        )
        return None
    return now, text


def lists(root: Path, tables: list[Table]) -> tuple[dict[Path, Change], list[str]]:
    """Each README.md that holds a list, as it is and as the cards say it should be, and
    why any other is left as it is."""
    sources: dict[str, list[Table]] = {}
    for table in sorted(tables, key=lambda t: t.path):
        sources.setdefault(table.source, []).append(table)
    problems: list[str] = []
    wanted: dict[Path, Change] = {}
    for source, own in sources.items():
        path = root / "data" / source / "README.md"
        block = _block(HEAD_SOURCE.format(source=source), [_line(t) for t in own])
        if change := _change(root, path, block, problems):
            wanted[path] = change
    top = root / "README.md"
    every = [_line(t) for t in sorted(tables, key=lambda t: t.path)]
    change = _change(root, top, _block(HEAD, every), problems)
    limit = config.DATA_README_CHARS
    if change and _seen(change[1]) > limit:
        by_source = [f"- `data/{s}/`: {count(len(own), 'table')}" for s, own in sources.items()]
        change = _change(root, top, _block(HEAD_SOURCES, by_source), problems)
        if change and _seen(change[1]) > limit:
            problems.append(
                f"README.md: {_seen(change[1]):,} characters with only the sources listed, "
                f"and agents are given the first {limit:,}, so it is left as it is: shorten the "
                "text around the list"
            )
            change = None
    if change:
        wanted[top] = change
    return wanted, problems


def check(root: Path) -> list[str]:
    """Every way the library at `root` breaks the convention. Reads only."""
    tables, problems = survey(root)
    if problems:
        return problems
    wanted, problems = lists(root, tables)
    return problems + [
        f"{path.relative_to(root).as_posix()}: its list of tables is not what the cards say; "
        f"`{COMMAND} {root}` writes it"
        for path, (now, text) in wanted.items()
        if now != text
    ]


def warning(root: Path, shown: int = 3) -> str | None:
    """What the user is told before a run given `root` with `--data` starts or resumes, when
    `root` is a library (it has a data/ folder) that fails the check. None when it passes,
    and for a folder that is not a library at all. It never stops the run: a stale list
    costs an agent time, it does not make a run wrong."""
    if not (root / "data").is_dir():
        return None
    try:
        problems = check(root)
    except Exception as e:  # a warning never stops a run, whatever the folder holds
        problems = [f"the check could not finish: {type(e).__name__}: {e}"]
    if not problems:
        return None
    first = f"The first {shown}:" if len(problems) > shown else "In full:"
    return "\n".join(
        [
            f"Warning: the data library {root} fails its check, "
            f"{count(len(problems), 'problem')}. {first}",
            *(f"  - {p}" for p in problems[:shown]),
            f"`task-swarm library check {root}` lists every one. This does not stop the run.",
        ]
    )
