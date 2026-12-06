"""The data library's check, on made-up libraries in a temporary folder."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from taskswarm import config, library, library_write
from taskswarm.__main__ import main
from taskswarm.db import DB

CARD = """---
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

Prose about the table.
"""


def table(root: Path, path: str, card: str = CARD, files: tuple[str, ...] = ("caged.parquet",)):
    folder = root / path
    folder.mkdir(parents=True)
    (folder / "README.md").write_text(card)
    for name in files:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(b"PAR1")
    (root / "lessons").mkdir(exist_ok=True)
    (root / "lessons" / "novo-caged.md").write_text("What is true of CAGED.\n")


def edit(card: str, field: str, value: str | None) -> str:
    """The card with `field` set to `value`, or left out when `value` is None."""
    lines = [line for line in card.splitlines() if not line.startswith(f"{field}:")]
    if value is not None:
        lines.insert(1, f"{field}: {value}")
    return "\n".join(lines) + "\n"


@pytest.fixture(autouse=True)
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """This machine's runs, none at first: a test never reads the real ones."""
    monkeypatch.setattr(config, "RUNS_ROOT", tmp_path / "runs")
    return tmp_path / "runs"


@pytest.fixture
def lib(tmp_path: Path) -> Path:
    root = tmp_path / "library"
    table(root, "data/novo-caged/monthly-by-occupation")
    (root / "README.md").write_text("# My library\n\nWhat it is for.\n")
    return root


def problems_of(root: Path) -> str:
    return "\n".join(library.check(root))


def test_a_good_library_passes_once_its_lists_are_written(lib: Path):
    assert "its list of tables is not what the cards say" in problems_of(lib)
    assert library_write.write(lib, out=lambda _: None) == []
    assert library.check(lib) == []
    top = (lib / "README.md").read_text()
    assert top.startswith("# My library\n\nWhat it is for.\n")
    line = "- `data/novo-caged/monthly-by-occupation/`: one month x occupation group (2 digits); Brazil; 2021-01 to 2026-09"
    assert line in top
    assert line in (lib / "data/novo-caged/README.md").read_text()


def test_the_list_is_replaced_in_place_and_the_prose_around_it_kept(lib: Path):
    library_write.write(lib, out=lambda _: None)
    readme = lib / "README.md"
    readme.write_text(readme.read_text() + "\n## Runs\n\nMy notes after the list.\n")
    table(lib, "data/ibge/names-census-2010", edit(CARD, "lesson", "none"))
    assert "README.md: its list of tables is not what the cards say" in problems_of(lib)
    library_write.write(lib, out=lambda _: None)
    text = readme.read_text()
    assert text.count(library.BEGIN) == 1
    assert text.index("names-census-2010") < text.index("My notes after the list.")
    assert text.startswith("# My library\n")
    assert library.check(lib) == []


@pytest.mark.parametrize(
    ("card", "said"),
    [
        (edit(CARD, "period", None), "the card has no `period`"),
        (edit(CARD, "licence", "CC-BY"), "is not `field: value` with a field of the card"),
        (edit(CARD, "checked", ""), "`checked` is empty"),
        (edit(CARD, "period", "since 2021"), "`period` is 'since 2021'"),
        (edit(CARD, "files", "[caged.parquet, gone.parquet]"), "no file in the folder matches it"),
        (edit(CARD, "files", "../other/x.parquet"), "relative to the table's folder"),
        (edit(CARD, "lesson", "lessons/ibge.md"), "its source's, lessons/novo-caged.md"),
        (
            edit(CARD, "source", "[Novo CAGED, PNAD]"),
            "a table built from several goes in data/derived/",
        ),
        ("Just prose.\n", "does not open with a card"),
        (edit(CARD, "period", "2021-13"), "`period` is '2021-13'"),
        (edit(CARD, "period", "2021-02-30"), "`period` is '2021-02-30'"),
        (edit(CARD, "period", "2026-09 to 2021-01"), "the first not after the second"),
        (edit(CARD, "period", "0000"), "`period` is '0000'"),
        (edit(CARD, "files", "."), "`files` names '.': name the files"),
    ],
)
def test_a_broken_card_is_named_with_what_to_do(tmp_path: Path, card: str, said: str):
    table(tmp_path, "data/novo-caged/monthly", card)
    found = problems_of(tmp_path)
    assert "data/novo-caged/monthly/README.md: " in found
    assert said in found


def test_a_lesson_named_must_exist(tmp_path: Path):
    table(tmp_path, "data/novo-caged/monthly")
    (tmp_path / "lessons" / "novo-caged.md").unlink()
    assert "names lessons/novo-caged.md, which does not exist" in problems_of(tmp_path)


@pytest.mark.parametrize("name", ["runs", "notes.md", "lessons-old"])
def test_a_library_holds_nothing_but_its_readme_data_and_lessons(lib: Path, name: str):
    """Earlier runs and what they concluded are kept outside the library."""
    (lib / name).mkdir() if "." not in name else (lib / name).write_text("A run found X.\n")
    (lib / ".git").mkdir()  # hidden: never read
    found = library.check(lib)
    assert len(found) == 1 and found[0].startswith(f"{name}{'/' * ('.' not in name)}: ")
    assert "a library holds only README.md, data/ and lessons/" in found[0]
    assert "kept outside the library, where no run is given it" in found[0]


@pytest.mark.parametrize("lesson", ["road-carriers", "derived", "ibge"])
def test_a_lesson_named_for_no_source_folder_is_named(lib: Path, lesson: str):
    """A lesson of a subject is told from a source's by its name: a source has data/<source>/."""
    (lib / "lessons" / f"{lesson}.md").write_text("What a study found.\n")
    found = library.check(lib)
    assert found == [
        f"lessons/{lesson}.md: no data/{lesson}/, so it is not a source's lesson. Name it for "
        "the source folder it describes; if it is about a subject or says what a study found, "
        "keep it outside the library, where no run is given it"
    ]


def test_a_derived_table_names_the_lesson_of_one_of_the_library_s_sources(lib: Path):
    card = edit(CARD, "source", "[Novo CAGED, IBGE PNAD]")
    table(lib, "data/derived/exposure-by-occupation", card)
    assert library_write.write(lib, out=lambda _: None) == []
    assert library.check(lib) == []


def test_lessons_that_is_a_file_is_named(lib: Path):
    (lib / "data/novo-caged/monthly-by-occupation/README.md").write_text(
        edit(CARD, "lesson", "none")
    )
    shutil.rmtree(lib / "lessons")
    (lib / "lessons").write_text("")
    assert library.check(lib) == ["lessons: a folder, of lessons/<source>.md"]


def test_a_table_is_one_format(tmp_path: Path):
    table(
        tmp_path,
        "data/novo-caged/monthly",
        edit(CARD, "files", "caged.*"),
        ("caged.parquet", "caged.csv"),
    )
    assert "a table is one format" in problems_of(tmp_path)


def test_files_may_be_split_by_year(lib: Path):
    card = edit(CARD, "files", "year=*/part.parquet")
    table(
        lib, "data/novo-caged/by-year", card, ("year=2021/part.parquet", "year=2022/part.parquet")
    )
    assert "by-year" not in problems_of(lib)


@pytest.mark.parametrize(
    ("make", "said"),
    [
        (
            lambda r: (r / "data/Novo_CAGED/monthly").mkdir(parents=True),
            "data/Novo_CAGED: a source's name",
        ),
        (
            lambda r: (r / "data/novo-caged/monthly").mkdir(parents=True),
            "data/novo-caged/monthly/: no README.md",
        ),
        (
            lambda r: (
                (r / "data/novo-caged").mkdir(parents=True)
                or (r / "data/novo-caged/x.csv").write_text("")
            ),
            "a file belongs in its table's folder",
        ),
        (
            lambda r: (r / "data").mkdir() or (r / "data/x.csv").write_text(""),
            "data/ holds only source folders",
        ),
        (
            lambda r: (
                (r / "data").mkdir()
                or (r / "lessons").mkdir()
                or (r / "lessons/CAGED notes.md").write_text("")
            ),
            "lessons/CAGED notes.md: a lesson is",
        ),
        (lambda r: None, "no data/ folder"),
        (lambda r: (r / "data/ibge").mkdir(parents=True), "data/ibge/: no table in it"),
    ],
)
def test_a_folder_out_of_place_is_named(tmp_path: Path, make, said: str):
    make(tmp_path)
    assert said in problems_of(tmp_path)


def test_a_derived_table_lists_its_sources(lib: Path):
    card = edit(edit(CARD, "source", "[Novo CAGED, IBGE PNAD]"), "lesson", "none")
    table(lib, "data/derived/exposure-by-occupation", card)
    assert library_write.write(lib, out=lambda _: None) == []
    assert "built from Novo CAGED, IBGE PNAD" in (lib / "README.md").read_text()
    table(lib, "data/derived/one-source", CARD)
    assert "two or more" in problems_of(lib)


def test_nothing_is_written_while_a_card_fails(lib: Path):
    table(lib, "data/ibge/names", edit(CARD, "place", None))
    before = (lib / "README.md").read_text()
    problems = library_write.write(lib, out=lambda _: None)
    assert "Nothing was written" in problems[-1]
    assert (lib / "README.md").read_text() == before
    assert not (lib / "data/novo-caged/README.md").exists()


def test_broken_markers_are_named_and_that_file_left_alone(lib: Path):
    (lib / "README.md").write_text(f"# Mine\n\n{library.END}\n{library.BEGIN}\n")
    problems = library_write.write(lib, out=lambda _: None)
    assert any(p.startswith("README.md: its marker lines are not one of each") for p in problems)
    assert (lib / "README.md").read_text() == f"# Mine\n\n{library.END}\n{library.BEGIN}\n"
    assert (lib / "data/novo-caged/README.md").exists()


def test_a_list_too_long_for_agents_lists_sources(lib: Path, monkeypatch: pytest.MonkeyPatch):
    for n in range(3):
        table(lib, f"data/ibge/table-{n}", edit(CARD, "lesson", "none"))
    library_write.write(lib, out=lambda _: None)
    assert "table-2" in (lib / "README.md").read_text()
    monkeypatch.setattr(config, "DATA_README_CHARS", len((lib / "README.md").read_text()) - 50)
    assert library_write.write(lib, out=lambda _: None) == []
    top = (lib / "README.md").read_text()
    assert "table-2" not in top
    assert "- `data/ibge/`: 3 tables" in top
    assert "- `data/novo-caged/`: 1 table\n" in top
    assert "table-2" in (lib / "data/ibge/README.md").read_text()
    assert library.check(lib) == []


def test_a_readme_too_long_even_with_sources_only_is_a_problem(
    lib: Path, monkeypatch: pytest.MonkeyPatch
):
    before = (lib / "README.md").read_text()
    monkeypatch.setattr(config, "DATA_README_CHARS", 100)
    problems = library_write.write(lib, out=lambda _: None)
    assert problems and "so it is left as it is: shorten the text around the list" in problems[0]
    assert (lib / "README.md").read_text() == before


def test_the_command_exits_1_on_a_problem_and_0_when_clean(
    lib: Path, capsys: pytest.CaptureFixture[str]
):
    assert main(["library", "check", str(lib)]) == 1
    assert "--write" in capsys.readouterr().out
    assert main(["library", "check", "--write", str(lib)]) == 0
    assert "wrote README.md" in capsys.readouterr().out
    assert main(["library", "check", str(lib)]) == 0
    assert "library: 1 table from 1 source;" in capsys.readouterr().out


def test_a_card_reads_lists_with_or_without_brackets_and_text_with_them(tmp_path: Path):
    card = edit(edit(CARD, "columns", "period, cbo2"), "checked", "[see the note below]")
    table(tmp_path, "data/novo-caged/monthly", "\ufeff" + card)
    tables, problems = library.survey(tmp_path)
    assert problems == []
    assert tables[0].card["columns"] == ["period", "cbo2"]
    assert tables[0].card["checked"] == "[see the note below]"


def test_hidden_files_are_not_part_of_a_table(tmp_path: Path):
    files = ("year=2021/part.parquet", "year=2021/.part.parquet.crc")
    table(tmp_path, "data/novo-caged/monthly", edit(CARD, "files", "year=*/*"), files)
    assert "monthly/README.md" not in problems_of(tmp_path)


def test_a_readme_not_in_utf8_is_left_as_it_is(lib: Path):
    latin = "# Biblioteca\n\nDados de admissão e demissão.\n".encode("latin-1")
    (lib / "README.md").write_bytes(latin)
    problems = library_write.write(lib, out=lambda _: None)
    assert problems == ["README.md: not UTF-8 text, so it is left as it is; save it as UTF-8"]
    assert (lib / "README.md").read_bytes() == latin


def test_writing_keeps_line_endings_mode_and_the_file_a_symlink_names(lib: Path):
    real = lib.parent / "notes" / "library-readme.md"  # outside: a library holds no notes/
    real.parent.mkdir()
    real.write_bytes(b"# Mine\r\n\r\nProse.\r\n")
    real.chmod(0o600)
    (lib / "README.md").unlink()
    (lib / "README.md").symlink_to(real)
    assert library_write.write(lib, out=lambda _: None) == []
    assert (lib / "README.md").is_symlink()
    text = real.read_bytes()
    assert text.startswith(b"# Mine\r\n\r\nProse.\r\n\r\n" + library.BEGIN.encode() + b"\r\n")
    assert b"\n" not in text.replace(b"\r\n", b"")
    assert real.stat().st_mode & 0o777 == 0o600
    assert library.check(lib) == []


def run_db(runs: Path, run: str, data_dir: Path, status: str) -> Path:
    """A run's database as the tool writes it, closed: no write-ahead log beside it."""
    (runs / run).mkdir(parents=True)
    db = DB(runs / run / "run.db")
    db.set_meta("config", {"run_id": run, "data_dir": str(data_dir)})
    db.set_meta("status", status)
    db.conn.close()
    return runs / run


def write(lib: Path, *never_resume: str) -> list[str]:
    return library_write.write(lib, never_resume, out=lambda _: None)


def test_the_readme_of_a_library_a_run_can_still_resume_with_is_not_changed(lib: Path, runs: Path):
    run_db(runs, "done-1", lib, "done")
    run_db(runs, "other-1", lib.parent, "paused")
    run_db(runs, "paused-1", lib, "paused")
    run_db(runs, "failed-1", lib, "failed")
    before = (lib / "README.md").read_text()
    problems = write(lib)
    assert "paused-1 (paused)" in problems[0] and "failed-1 (failed)" in problems[0]
    assert "--never-resume failed-1 --never-resume paused-1" in problems[0]
    assert "done-1" not in problems[0] and "other-1" not in problems[0]
    assert problems[-1] == "Nothing was written."
    assert (lib / "README.md").read_text() == before
    assert not (lib / "data/novo-caged/README.md").exists()
    assert write(lib, "paused-1", "failed-1") == []
    assert library.BEGIN in (lib / "README.md").read_text()


def test_a_run_given_one_source_folder_holds_that_folder_s_readme(lib: Path, runs: Path):
    assert write(lib) == []
    run_db(runs, "caged-1", lib / "data/novo-caged", "paused")
    table(lib, "data/ibge/names", edit(CARD, "lesson", "none"))
    assert write(lib) == []  # data/novo-caged/README.md is unchanged: nothing to hold
    table(lib, "data/novo-caged/yearly")
    before = (lib / "data/novo-caged/README.md").read_text()
    problems = write(lib)
    assert "caged-1 (paused)" in problems[0]
    assert (lib / "data/novo-caged/README.md").read_text() == before


def test_a_run_whose_database_cannot_be_read_holds_the_readme(lib: Path, runs: Path):
    (runs / "cut-1").mkdir(parents=True)
    (runs / "cut-1" / "run.db").write_bytes(b"not a database, cut off by a power cut")
    problems = write(lib)
    assert "cut-1 (its run.db can't be read)" in problems[0]
    assert main(["library", "check", "--write", "--never-resume", "cut-1", str(lib)]) == 0


def test_never_resume_names_a_run_that_can_resume_and_goes_with_write(lib: Path, runs: Path):
    run_db(runs, "paused-1", lib, "paused")
    problems = write(lib, "paused1")
    assert problems[0].startswith("--never-resume paused1: no run of that name")
    assert "--never-resume paused-1" in problems[1]
    with pytest.raises(SystemExit, match="goes with --write"):
        main(["library", "check", "--never-resume", "paused-1", str(lib)])


def snapshot(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir())}


@pytest.mark.parametrize("run", ["smoke#1", "a?b", "50%"])
def test_reading_the_runs_writes_nothing_in_their_folders(lib: Path, runs: Path, run: str):
    paused = run_db(runs, run, lib, "paused")
    done = run_db(runs, "done-1", lib, "done")
    done.chmod(0o555)
    before = {p.name for p in runs.iterdir()}, snapshot(paused), snapshot(done)
    try:
        problems = write(lib)
        assert f"{run} (paused)" in problems[0] and "done-1" not in problems[0]
        assert ({p.name for p in runs.iterdir()}, snapshot(paused), snapshot(done)) == before
    finally:
        done.chmod(0o755)


def test_a_run_still_open_is_read(lib: Path, runs: Path):
    folder = run_db(runs, "live-1", lib, "running")
    db = DB(folder / "run.db")  # open, as a running run holds it: a write-ahead log beside it
    db.set_meta("status", "running")
    try:
        assert "live-1 (running)" in write(lib)[0]
    finally:
        db.conn.close()


def test_a_period_may_end_with_a_coarser_date(tmp_path: Path):
    for period in ("2021-06 to 2021", "2021-03-15 to 2021-03", "2021 to 2021-01"):
        assert library._period(period), period
    assert not library._period("2021-04 to 2021-03-31")


def test_a_byte_order_mark_before_the_list_is_kept(lib: Path):
    readme = lib / "README.md"
    readme.unlink()
    write(lib)  # a README.md that is the list alone, its first line a marker
    readme.write_text("\ufeff" + readme.read_text())
    assert library.check(lib) == []
    table(lib, "data/ibge/names", edit(CARD, "lesson", "none"))
    assert write(lib) == []
    assert readme.read_text().startswith("\ufeff" + library.BEGIN)
    assert "data/ibge/names" in readme.read_text()


def test_a_crlf_readme_is_measured_as_agents_read_it(lib: Path, monkeypatch: pytest.MonkeyPatch):
    write(lib)
    readme = lib / "README.md"
    readme.write_bytes(readme.read_bytes().replace(b"\n", b"\r\n"))
    monkeypatch.setattr(config, "DATA_README_CHARS", len(readme.read_text().strip()))
    assert library.check(lib) == []  # the CR bytes alone would push it past the limit


def test_a_temporary_file_left_by_a_power_cut_is_removed_by_the_next_write(lib: Path):
    stale = lib / ".README.md.0badf00d.writing"
    stale.write_text("half a list")
    assert write(lib) == []
    assert not stale.exists()
    assert [p.name for p in lib.iterdir() if p.name.startswith(".")] == []


def test_a_readme_that_is_a_folder_is_named(lib: Path):
    (lib / "README.md").unlink()
    (lib / "README.md").mkdir()
    assert write(lib) == ["README.md: not a file, so it is left as it is; the list goes in a file"]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The runs `task-swarm run` and `resume` start: none is executed, no model is called."""
    from taskswarm import confinement, orchestrator

    started: list[str] = []

    async def execute(run) -> None:
        started.append(run.cfg.run_id)

    monkeypatch.setattr(orchestrator, "execute", execute)
    monkeypatch.setattr(config, "read_api_key", lambda: "not-a-key")
    monkeypatch.setattr(confinement, "dns_problem", lambda: None)  # whatever this host's DNS
    return started


def test_a_run_given_a_library_that_fails_its_check_warns_and_starts_all_the_same(
    lib: Path, started: list[str], capsys: pytest.CaptureFixture[str]
):
    (lib / "data/novo-caged/monthly-by-occupation/README.md").write_text(edit(CARD, "row", None))
    table(lib, "data/novo-caged/Bad-Name")
    table(lib, "data/novo-caged/no-lesson", edit(CARD, "lesson", "lessons/nowhere.md"))
    table(lib, "data/novo-caged/no-file", files=())
    main(["run", "--id", "r", "--data", str(lib), "do a thing"])
    out = capsys.readouterr().out
    assert f"Warning: the data library {lib} fails its check, 4 problems. The first 3:" in out
    assert "the card has no `row`" in out and "no file in the folder matches it" in out
    assert "lessons/nowhere.md" not in out  # the fourth, in folder order
    assert f"`task-swarm library check {lib}` lists every one. This does not stop the run." in out
    main(["resume", "r"])
    assert "fails its check, 4 problems" in capsys.readouterr().out
    assert started == ["r", "r"]


def test_a_library_that_passes_and_a_plain_folder_get_no_warning(
    lib: Path, tmp_path: Path, started: list[str], capsys: pytest.CaptureFixture[str]
):
    library_write.write(lib, out=lambda _: None)
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "notes.csv").write_text("a,b\n")
    for name, folder in (("lib", lib), ("plain", plain)):
        main(["run", "--id", name, "--data", str(folder), "do a thing"])
    assert "Warning" not in capsys.readouterr().out and started == ["lib", "plain"]
    assert library.warning(lib / "data") is None  # a source folder is not a library either


def test_a_check_that_fails_or_is_interrupted_is_a_run_s_own_affair(
    lib: Path, started: list[str], monkeypatch: pytest.MonkeyPatch, capsys
):
    def broken(root: Path) -> list[str]:
        raise RuntimeError("something in the folder")

    monkeypatch.setattr(library, "check", broken)
    main(["run", "--id", "broken", "--data", str(lib), "do a thing"])
    out = capsys.readouterr().out
    assert "the check could not finish: RuntimeError: something in the folder" in out
    assert started == ["broken"]

    def interrupted(root: Path) -> list[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(library, "check", interrupted)
    assert main(["run", "--id", "stopped", "--data", str(lib), "do a thing"]) == 130
    assert "continue with: task-swarm resume stopped" in capsys.readouterr().out
    assert DB(config.RUNS_ROOT / "stopped/run.db").get_meta("status") == "interrupted"


def test_the_command_line_imports_no_orchestrator_to_read_its_arguments():
    import subprocess
    import sys

    code = (
        "import sys\nfrom taskswarm.__main__ import main\ntry: main(['list', '--help'])\n"
        "except SystemExit: pass\nprint(sorted(m for m in sys.modules if m.startswith('taskswarm')))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout
    assert "taskswarm.library_draft" in out and "taskswarm.orchestrator" not in out


def test_a_run_given_a_library_with_a_name_in_another_encoding_starts(
    lib: Path, started: list[str], capsys: pytest.CaptureFixture[str]
):
    os.makedirs(os.fsencode(lib / "data/novo-caged") + b"/caf\xe9")
    assert main(["run", "--id", "probe", "--data", str(lib), "do a thing"]) == 1  # not done
    assert "data/novo-caged/caf\\udce9" in capsys.readouterr().out and started == ["probe"]
