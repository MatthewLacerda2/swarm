"""Drafting a table's card from its files, on made-up Parquet files in a temporary folder."""

from __future__ import annotations

import os
import re
import shlex
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from swarm import config, library, library_write
from swarm.__main__ import main

FILLED = {
    "source": "Novo CAGED (Ministry of Labour)",
    "row": "one month x occupation group",
    "place": "Brazil",
    "made_by": "a test, 2026-12-05",
    "checked": "by hand",
    "lesson": "none",
    "period": "2021-01 to 2026-09",  # a person confirms the draft's suggestion, or corrects it
}


@pytest.fixture(autouse=True)
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """This machine's runs, none: a test never reads the real ones."""
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")


def parquet(path: Path, statistics: bool = True, **columns: list) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table(columns), path, write_statistics=statistics)
    return path


def caged(folder: Path, name: str = "caged.parquet") -> Path:
    days = [date(2021, 1, 4), date(2026, 9, 30), None]
    return parquet(folder / name, period=days, cbo2=["21", "35", "41"])


def fill(card: str) -> str:
    """The card with every placeholder of a person's field filled in."""
    lines = card.splitlines()
    for i, line in enumerate(lines):
        key = line.partition(":")[0]
        if key in FILLED:
            lines[i] = f"{key}: {FILLED[key]}"
    return "\n".join(lines) + "\n"


def draft(capsys: pytest.CaptureFixture[str], *args: str | Path) -> tuple[int, str]:
    code = main(["library", "draft", *map(str, args)])
    return code, capsys.readouterr().out


def write_one(capsys: pytest.CaptureFixture[str], folder: Path) -> tuple[int, str]:
    """`library draft --write LIBRARY data/<source>/<table>`, for a table's folder."""
    root = folder.parents[2]
    return draft(capsys, "--write", root, folder.relative_to(root))


def test_a_draft_reads_files_columns_and_period_and_leaves_the_rest_to_fill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    folder = tmp_path / "library/data/novo-caged/monthly"
    caged(folder)
    code, out = draft(capsys, folder)
    assert code == 0 and not (folder / "README.md").exists()
    card, problems = library.parse_card(out)
    assert card["files"] == ["caged.parquet"] and card["columns"] == ["period", "cbo2"]
    suggested = "<fill in: confirm 2021-01-04 to 2026-09-30, from the column `period`>"
    assert card["period"] == suggested and "from its files: 3 rows.\n" in out
    assert sorted(p.split("`")[1] for p in problems) == sorted(FILLED)
    assert all("still the draft's `<fill in: ...>`" in p for p in problems)
    assert "who publishes novo-caged" in out and "lessons/novo-caged.md, or none" in out


def test_a_written_draft_once_filled_in_passes_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    folder = root / "data/novo-caged/monthly"
    caged(folder)
    code, out = write_one(capsys, folder)
    assert code == 0 and out == "wrote data/novo-caged/monthly/README.md\n"
    readme = folder / "README.md"
    assert "the card has no" not in "\n".join(library.check(root))
    assert any("still the draft's" in p for p in library.check(root))
    readme.write_text(fill(readme.read_text()))
    assert library_write.write(root, out=lambda _: None) == []
    assert library.check(root) == []


def test_a_draft_never_writes_over_a_readme(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    folder = tmp_path / "data/novo-caged/monthly"
    caged(folder)
    (folder / "README.md").write_text("Notes of mine, no card.\n")
    code, out = write_one(capsys, folder)
    assert code == 1 and "already there, and a draft never writes over one" in out
    assert (folder / "README.md").read_text() == "Notes of mine, no card.\n"
    (folder / "README.md").unlink()
    elsewhere = tmp_path / "elsewhere.md"
    (folder / "README.md").symlink_to(elsewhere)  # dangling: writing through it would create it
    assert write_one(capsys, folder)[0] == 1
    assert not elsewhere.exists() and (folder / "README.md").is_symlink()
    assert sorted(p.name for p in folder.iterdir()) == ["README.md", "caged.parquet"]


def test_drafting_a_library_does_each_table_without_a_card(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    caged(root / "data/novo-caged/carded")
    (root / "data/novo-caged/carded/README.md").write_text("---\nrow: half a card\n---\n")
    for year in (2021, 2022):
        caged(root / f"data/novo-caged/by-year/year={year}", "part-0.parquet")
    caged(root / "data/derived/joined")
    (root / "data/novo-caged/empty").mkdir()
    code, out = draft(capsys, "--all", "--write", root)
    assert code == 1
    assert "wrote data/derived/joined/README.md" in out
    assert "data/novo-caged/empty/: no Parquet file in it" in out
    assert out.endswith("wrote 2 cards; 1 table already has one; 1 table not drafted\n")
    assert (root / "data/novo-caged/carded/README.md").read_text() == "---\nrow: half a card\n---\n"
    by_year = (root / "data/novo-caged/by-year/README.md").read_text()
    assert "files: **/*.parquet" in by_year and "6 rows in 2 files" in by_year
    assert "columns: [period, cbo2, year]" in by_year
    assert library._files(root / "data/novo-caged/by-year", ["**/*.parquet"]) == []
    joined = (root / "data/derived/joined/README.md").read_text()
    assert "source: [<fill in: a source it is built from>, <fill in: another>]" in joined


def test_a_library_drafted_without_write_is_printed_and_left_as_it_is(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    caged(root / "data/novo-caged/monthly")
    code, out = draft(capsys, "--all", root)
    assert code == 0 and out.startswith("==> data/novo-caged/monthly/README.md <==\n---\n")
    assert out.endswith("drafted 1 card; 0 tables already have one; 0 tables not drafted\n")
    assert not (root / "data/novo-caged/monthly/README.md").exists()


@pytest.mark.parametrize(
    ("column", "period"),
    [
        (["2021-01", "2026-09"], "2021-01 to 2026-09"),
        (["2024-02-29", "2024-02-29"], "2024-02-29"),
        (["2111", "9999"], None),  # four digits alone are a code as often as a year
        (["2021-01", "2026-09-30"], None),  # two forms: which is it?
        (["2021-13", "2026-09"], None),  # not a real month
    ],
)
def test_a_text_column_gives_the_period_only_when_it_holds_dates(
    tmp_path: Path, column: list[str], period: str | None
):
    from swarm import library_draft

    parquet(tmp_path / "t.parquet", month=column)
    assert library_draft.read(tmp_path).period == (period or "")


def test_a_period_is_read_without_statistics_and_across_files(tmp_path: Path):
    from swarm import library_draft

    stamps = [datetime(2020, 5, 1, 12, tzinfo=UTC)]
    parquet(tmp_path / "a.parquet", False, at=stamps, extra=[1])
    parquet(tmp_path / "b.parquet", False, at=[datetime(2019, 1, 2, tzinfo=UTC)])
    found = library_draft.read(tmp_path)
    assert found.period == "2019-01-02 to 2020-05-01" and found.columns == ["at", "extra"]
    assert found.partial == ["`extra`"]


def test_a_file_that_is_not_parquet_is_named_and_nothing_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    folder = tmp_path / "data/novo-caged/monthly"
    folder.mkdir(parents=True)
    (folder / "bad.parquet").write_bytes(b"PAR1 not really")
    code, out = write_one(capsys, folder)
    assert code == 1 and "a Parquet file in it can't be read" in out
    assert not (folder / "README.md").exists()


def test_without_pyarrow_the_command_says_how_to_install_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for name in [m for m in sys.modules if m == "pyarrow" or m.startswith("pyarrow.")]:
        monkeypatch.setitem(sys.modules, name, None)  # importing it now fails
    with pytest.raises(SystemExit) as e:
        main(["library", "draft", "--write", str(tmp_path)])
    assert "`uv sync --extra parquet`" in str(e.value)
    assert "pip" not in str(e.value)  # the tool is not on PyPI; `swarm` there is a game
    assert list(tmp_path.iterdir()) == []


def test_nothing_but_the_draft_imports_pyarrow():
    tool = Path(__file__).parent.parent / "swarm"
    imports = re.compile(r"^\s*(?:import|from) pyarrow\b", re.MULTILINE)
    importers = {p.name for p in tool.rglob("*.py") if imports.search(p.read_text())}
    assert importers == {"library_draft.py"}


def test_no_card_is_written_in_a_folder_a_run_that_can_resume_was_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from swarm.db import DB

    folder = tmp_path / "data/novo-caged/monthly"
    caged(folder)
    (config.RUNS_ROOT / "paused").mkdir(parents=True)
    db = DB(config.RUNS_ROOT / "paused/run.db")
    db.set_meta("config", {"run_id": "paused", "data_dir": str(folder)})
    db.set_meta("status", "interrupted")
    db.conn.close()
    code, out = write_one(capsys, folder)
    assert code == 1 and "not written: paused (interrupted) can still resume" in out
    assert not (folder / "README.md").exists()
    assert draft(capsys, folder)[0] == 0  # printing it changes nothing
    caged(tmp_path / "data/novo-caged/other")
    assert write_one(capsys, tmp_path / "data/novo-caged/other")[0] == 0


def test_a_card_is_written_only_where_the_check_of_the_library_named_reads_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    # Folders called `data` above a library are common: no name outside it decides.
    for root in (tmp_path / "mnt/data/work/library", tmp_path / "srv/data/library"):
        caged(root / "data/novo-caged/monthly")
        for folder in (root, root / "data", root / "data/novo-caged"):
            with pytest.raises(SystemExit) as e:
                main(["library", "draft", "--write", str(folder)])
            assert "--write names the library and the table" in str(e.value)
        tables = ("data", "data/novo-caged", "data/novo-caged/monthly/part", "data/../data/x/y")
        for table in tables:
            (root / table).mkdir(parents=True, exist_ok=True)
            with pytest.raises(SystemExit) as e:
                main(["library", "draft", "--write", str(root), table])
            assert "a table is named in its library as data/<source>/<table>" in str(e.value)
        assert not list(root.rglob("README.md"))
        assert write_one(capsys, root / "data/novo-caged/monthly")[0] == 0
        assert [p.relative_to(root).as_posix() for p in root.rglob("README.md")] == [
            "data/novo-caged/monthly/README.md"
        ]
        assert "monthly/README.md: `row` is still the draft's" in "\n".join(library.check(root))
    code, out = draft(capsys, tmp_path / "srv/data/library")  # printing writes nothing
    assert code == 0 and out.startswith("---\n") and len(list(tmp_path.rglob("README.md"))) == 2


@pytest.mark.parametrize(
    "column",
    [
        pa.array([3_000_000], pa.date32()),  # past the year 9999
        pa.array([-800_000], pa.date32()),  # before the year 1
        pa.array([10**18 * 9], pa.timestamp("us")),
        pa.array([1_600_000_000_123_456_789], pa.timestamp("ns")),  # not a whole microsecond
    ],
)
def test_dates_python_cannot_hold_cost_only_the_period(tmp_path: Path, column: pa.Array):
    from swarm import library_draft

    for statistics in (True, False):
        parquet(tmp_path / "t.parquet", statistics, day=column)
        found = library_draft.read(tmp_path)
        assert found.columns == ["day"] and found.period == ""


def test_two_columns_of_one_name_cost_only_the_period(tmp_path: Path):
    from swarm import library_draft

    days = pa.array([date(2021, 1, 1)])
    pq.write_table(pa.Table.from_arrays([days, days], names=["day", "day"]), tmp_path / "t.parquet")
    pq.write_table(
        pa.Table.from_arrays([days, days], names=["day", "day"]),
        tmp_path / "u.parquet",
        write_statistics=False,
    )
    assert library_draft.read(tmp_path).period == ""


def test_one_table_that_fails_never_stops_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
):
    from swarm import library_draft

    root = tmp_path / "library"
    for name in ("a-broken", "b-locked", "c-fine"):
        caged(root / f"data/novo-caged/{name}")
    read = library_draft.read

    def breaks(folder: Path) -> library_draft.Draft:
        if folder.name == "a-broken":
            raise OverflowError("date value out of range")
        return read(folder)

    monkeypatch.setattr(library_draft, "read", breaks)
    (root / "data/novo-caged/b-locked").chmod(0o555)
    try:
        code, out = draft(capsys, "--all", "--write", root)
    finally:
        (root / "data/novo-caged/b-locked").chmod(0o755)
    assert code == 1
    assert "a-broken/: a Parquet file in it can't be read: OverflowError: date value" in out
    assert "b-locked/README.md: not written: Permission denied" in out
    assert out.endswith("wrote 1 card; 0 tables already have one; 2 tables not drafted\n")
    assert (root / "data/novo-caged/c-fine/README.md").exists()


def test_names_a_card_cannot_hold_are_not_written_as_they_are(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    folder = root / "data/novo-caged/odd"
    for name in ("a,b.parquet", "x[1].parquet"):
        parquet(folder / name, period=[date(2021, 1, 1)])
    assert write_one(capsys, folder)[0] == 0
    card = (folder / "README.md").read_text()
    assert "files: *.parquet" in card
    assert library._files(folder, ["*.parquet"]) == []
    (folder / "README.md").unlink()
    parquet(folder / "a,b.parquet", **{"a,b": [1]})
    (folder / "x[1].parquet").unlink()
    assert write_one(capsys, folder)[0] == 0
    columns = library.parse_card((folder / "README.md").read_text())[0]["columns"]
    assert columns == ["<fill in: the columns: a name in the files can't stand in a card as it is>"]


@pytest.mark.parametrize("odd", ["when\n---", "a\x85b", "a\u2028b", "a\rb", " padded"])
def test_one_rule_for_every_name_a_card_cannot_hold(tmp_path: Path, odd: str):
    from swarm import library_draft

    table = pa.table({odd: [date(2021, 1, 1)], "plain": [1]})
    pq.write_table(table, tmp_path / f"{odd}.parquet")
    card = library_draft.read(tmp_path).card("novo-caged", False)
    parsed, problems = library.parse_card(card)
    assert len(card.splitlines()) == 13 and "is not `field: value`" not in "".join(problems)
    assert parsed["files"] == ["*.parquet"] and "a name in the files" in parsed["columns"][0]
    assert parsed["period"] == "<fill in: confirm 2021-01-01, from a column>"


def test_a_period_found_is_a_suggestion_the_check_refuses_until_confirmed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    folder = root / "data/novo-caged/one"
    parquet(folder / "t.parquet", born=[date(1900, 1, 1)])  # a birth date, or "unknown"
    assert write_one(capsys, folder) == (0, "wrote data/novo-caged/one/README.md\n")
    card = (folder / "README.md").read_text()
    assert "period: <fill in: confirm 1900-01-01, from the column `born`>\n" in card
    assert "from its files: 1 row.\n" in card
    suggested = "<fill in: confirm 1900-01-01, from the column `born`>"
    (folder / "README.md").write_text(fill(card).replace("2021-01 to 2026-09", suggested))
    assert "`period` is still the draft's `<fill in: ...>`" in "\n".join(library.check(root))
    (folder / "README.md").write_text(fill(card).replace("2021-01 to 2026-09", "1900-01-01"))
    assert library_write.write(root, out=lambda _: None) == [] and library.check(root) == []


def test_a_hidden_table_or_source_is_refused_as_the_check_never_reads_it(tmp_path: Path):
    root = tmp_path / "library"
    for table in ("data/novo-caged/.monthly", "data/.novo-caged/monthly"):
        caged(root / table)
        with pytest.raises(SystemExit) as e:
            main(["library", "draft", "--write", str(root), table])
        assert "a table is named in its library as data/<source>/<table>" in str(e.value)
    assert not list(root.rglob("README.md"))


def test_the_hint_for_a_readme_already_there_works_from_anywhere(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    folder = tmp_path / "my library/data/novo-caged/monthly"
    caged(folder)
    (folder / "README.md").write_text("Notes of mine.\n")
    out = write_one(capsys, folder)[1]
    hint = out.split("`")[1]
    assert hint == f"swarm library draft '{folder}'"
    assert main(shlex.split(hint)[1:]) == 0 and capsys.readouterr().out.startswith("---\n")


def test_a_bug_in_the_card_is_not_blamed_on_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from swarm import library_draft

    def broken(self, source: str, derived: bool) -> str:
        raise AssertionError("a field more")

    caged(tmp_path / "library/data/novo-caged/monthly")
    monkeypatch.setattr(library_draft.Draft, "card", broken)
    with pytest.raises(AssertionError, match="a field more"):
        main(["library", "draft", "--all", str(tmp_path / "library")])


def latin1(root: Path) -> Path:
    """A library with a table whose folder's name is Latin-1 bytes, as old Brazilian files have."""
    caged(root / "data/novo-caged/monthly")
    odd = os.fsencode(root / "data/novo-caged") + b"/caf\xe9"
    os.makedirs(odd)
    with open(odd + b"/t.parquet", "wb") as f:  # pyarrow takes no such name itself
        pq.write_table(pa.table({"n": [1]}), f)
    return Path(os.fsdecode(odd))


def test_a_name_in_another_encoding_never_stops_a_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    odd = latin1(root)
    assert main(["library", "check", str(root)]) == 1
    assert "data/novo-caged/caf\\udce9: a table's name is" in capsys.readouterr().out
    code, out = draft(capsys, "--all", "--write", root)
    assert code == 0 and "wrote data/novo-caged/caf\\udce9/README.md" in out
    card, _ = library.parse_card((odd / "README.md").read_text())
    assert card["source"] == "<fill in: who publishes novo-caged>"
