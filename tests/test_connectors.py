"""The connectors' descriptions (connectors/tables/, connectors/lessons/) pass the
library's check, laid out as the connectors put them in a library."""

from __future__ import annotations

import shutil
from pathlib import Path

from taskswarm import library

CONNECTORS = Path(__file__).resolve().parents[1] / "connectors"
DESCRIPTIONS = sorted((CONNECTORS / "tables").glob("*/*.md"))


def as_installed(root: Path) -> Path:
    """A library holding every description where convert.py and build_chaves.py put it,
    data/<source>/<table>/README.md and lessons/<source>.md, with a stand-in for each
    file its card names: no data is in the repository."""
    for description in DESCRIPTIONS:
        folder = root / "data" / description.parent.name / description.stem
        folder.mkdir(parents=True)
        shutil.copyfile(description, folder / "README.md")
        card, _ = library.parse_card(description.read_text())
        files = card.get("files", [])
        for pattern in [files] if isinstance(files, str) else files:
            (folder / pattern.replace("**/", "").replace("*", "x")).write_bytes(b"PAR1")
    shutil.copytree(CONNECTORS / "lessons", root / "lessons")
    return root


def test_every_description_opens_with_a_card_of_the_right_form() -> None:
    assert DESCRIPTIONS, "connectors/tables/<source>/<table>.md: none found"
    for description in DESCRIPTIONS:
        _, problems = library.parse_card(description.read_text())
        assert problems == [], description.relative_to(CONNECTORS.parent)


def test_the_descriptions_make_a_library_that_passes_the_check(tmp_path: Path) -> None:
    tables, problems = library.survey(as_installed(tmp_path))
    assert problems == []
    assert len(tables) == len(DESCRIPTIONS)


def test_only_tables_are_under_tables() -> None:
    # convert.py reads tables/<source>/<table>.md: a file anywhere else is read by nobody.
    stray = [
        p.relative_to(CONNECTORS).as_posix()
        for p in (CONNECTORS / "tables").rglob("*")
        if p.is_file() and p not in DESCRIPTIONS
    ]
    assert stray == []
