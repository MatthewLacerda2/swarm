"""Drafting a table's card from its files, on made-up Parquet files in a temporary folder."""

from __future__ import annotations

import re
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from taskswarm import config, library, library_write
from taskswarm.__main__ import main

FILLED = {
    "source": "Novo CAGED (Ministry of Labour)",
    "row": "one month x occupation group",
    "place": "Brazil",
    "made_by": "a test, 2026-12-05",
    "checked": "by hand",
    "lesson": "none",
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


def test_a_draft_reads_files_columns_and_period_and_leaves_the_rest_to_fill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    folder = tmp_path / "library/data/novo-caged/monthly"
    caged(folder)
    code, out = draft(capsys, folder)
    assert code == 0 and not (folder / "README.md").exists()
    card, problems = library.parse_card(out)
    assert card["files"] == ["caged.parquet"] and card["columns"] == ["period", "cbo2"]
    assert card["period"] == "2021-01-04 to 2026-09-30"
    assert "3 rows; `period` is the span of the column `period`" in out
    assert sorted(p.split("`")[1] for p in problems) == sorted(FILLED)
    assert all("still the draft's `<fill in: ...>`" in p for p in problems)
    assert "who publishes novo-caged" in out and "lessons/novo-caged.md, or none" in out


def test_a_written_draft_once_filled_in_passes_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    folder = root / "data/novo-caged/monthly"
    caged(folder)
    code, out = draft(capsys, "--write", folder)
    assert code == 0 and out == f"wrote {folder}/README.md\n"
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
    code, out = draft(capsys, "--write", folder)
    assert code == 1 and "already there, and a draft never writes over one" in out
    assert (folder / "README.md").read_text() == "Notes of mine, no card.\n"
    (folder / "README.md").unlink()
    elsewhere = tmp_path / "elsewhere.md"
    (folder / "README.md").symlink_to(elsewhere)  # dangling: writing through it would create it
    assert draft(capsys, "--write", folder)[0] == 1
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
    from taskswarm import library_draft

    parquet(tmp_path / "t.parquet", month=column)
    assert library_draft.read(tmp_path).period == (period or "")


def test_a_period_is_read_without_statistics_and_across_files(tmp_path: Path):
    from taskswarm import library_draft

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
    code, out = draft(capsys, "--write", folder)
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
    assert list(tmp_path.iterdir()) == []


def test_nothing_but_the_draft_imports_pyarrow():
    tool = Path(__file__).parent.parent / "taskswarm"
    imports = re.compile(r"^\s*(?:import|from) pyarrow\b", re.MULTILINE)
    importers = {p.name for p in tool.rglob("*.py") if imports.search(p.read_text())}
    assert importers == {"library_draft.py"}


def test_no_card_is_written_in_a_folder_a_run_that_can_resume_was_given(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    from taskswarm.db import DB

    folder = tmp_path / "data/novo-caged/monthly"
    caged(folder)
    (config.RUNS_ROOT / "paused").mkdir(parents=True)
    db = DB(config.RUNS_ROOT / "paused/run.db")
    db.set_meta("config", {"run_id": "paused", "data_dir": str(folder)})
    db.set_meta("status", "interrupted")
    db.conn.close()
    code, out = draft(capsys, "--write", folder)
    assert code == 1 and "not written: paused (interrupted) can still resume" in out
    assert not (folder / "README.md").exists()
    assert draft(capsys, folder)[0] == 0  # printing it changes nothing
    caged(tmp_path / "data/novo-caged/other")
    assert draft(capsys, "--write", tmp_path / "data/novo-caged/other")[0] == 0


def test_a_card_is_written_only_in_a_table_folder_where_the_check_reads_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    root = tmp_path / "library"
    caged(root / "data/novo-caged/monthly")
    deeper = root / "data/novo-caged/monthly/part"
    for folder in (root, root / "data", root / "data/novo-caged", deeper):
        folder.mkdir(exist_ok=True)
        with pytest.raises(SystemExit) as e:
            main(["library", "draft", "--write", str(folder)])
        assert "not a table's folder, data/<source>/<table>/ in a library" in str(e.value)
    assert not list(root.rglob("README.md"))
    code, out = draft(capsys, root / "data/novo-caged")  # printing it writes nothing
    assert code == 0 and out.startswith("---\n") and not list(root.rglob("README.md"))
