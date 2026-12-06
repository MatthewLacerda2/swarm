"""IBGE's aggregates, per municipality, into Parquet tables in the task-swarm library.

    uv run --with pyarrow python -I ibge.py

Reads IBGE's aggregates API (servicodados.ibge.gov.br, plain HTTP and JSON, no key) and
writes each table in AGGREGATES to data/ibge/<table>/ under LIBRARY, the library's root,
the folder a run is given with --data (default ./library). No page is scraped.

Each table's folder gets its README.md, the card and description in tables/ibge/ next to
this script, and the library gets lessons/ibge.md, once the table's file is whole. A
README.md or a lesson the library already has is never overwritten. The card's `columns`
must name the columns written, in order, or the table is not written.

Safe to run again after a power cut or a lost connection: a table whose file exists is
skipped, a file only gets its final name once it is complete, and a request that fails is
tried again for a few minutes before the script stops.

Two checks stop the script before a table is written: IBGE's years for the aggregate are
still the ones its entry names (a new year means a new file, card and figures), and the
municipalities add up to IBGE's own figure for Brazil, year by year, for each variable
that adds up (a table missing municipalities, or read wrong, does not add up).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

if "LIBRARY_DATA" in os.environ:
    sys.exit("LIBRARY_DATA is gone: set LIBRARY to the library's root, the folder holding data/")
HERE = Path(__file__).resolve().parent
LIB = Path(os.environ.get("LIBRARY", "library")).resolve()
API = "https://servicodados.ibge.gov.br/api/v3/agregados"
CAP = 100_000  # values in one request: IBGE refuses more (lessons/ibge.md)
KEYS = ["ano", "municipio_ibge", "municipio", "uf"]


@dataclass(frozen=True)
class Aggregate:
    """One IBGE aggregate as one table of the library: a row per municipality and year."""

    name: str  # the table's folder, data/ibge/<name>/
    number: int  # the aggregate's number in SIDRA
    years: tuple[str, str]  # the first and the last IBGE publishes, as the file is named
    variables: dict[int, tuple[str, type]]  # IBGE's variable: its column, int or float
    additive: tuple[int, ...]  # the variables whose municipalities sum to Brazil's figure
    gaps: dict[str, int]  # per year, how far IBGE's municipalities sum above Brazil's figure
    why: str

    @property
    def file(self) -> str:
        first, last = self.years
        return (
            f"{self.name}-{first}.parquet"
            if first == last
            else f"{self.name}-{first}-{last}.parquet"
        )

    @property
    def columns(self) -> list[str]:
        return KEYS + [column for column, _ in self.variables.values()]


# The list of aggregates, in one place. These three are the ones five filed runs fetched
# again each time (issue 67 counted the records citing each). The next candidate is
# CEMPRE, companies and employees by activity and municipality, which needs a
# classification (the activity) besides the variables: not read here yet.
AGGREGATES = (
    Aggregate(
        name="municipal-gdp",
        number=5938,
        years=("2002", "2023"),
        variables={
            37: ("pib", int),
            543: ("impostos_liquidos", int),
            498: ("vab", int),
            513: ("vab_agropecuaria", int),
            517: ("vab_industria", int),
            6575: ("vab_servicos", int),
            525: ("vab_administracao_publica", int),
        },
        additive=(37, 543, 498, 513, 517, 6575, 525),
        gaps={},
        why="the size of a local economy, cited in 15 records",
    ),
    Aggregate(
        name="census-population-and-area",
        number=4714,
        years=("2022", "2022"),
        variables={93: ("populacao", int), 6318: ("area_km2", float), 614: ("densidade", float)},
        additive=(93,),
        gaps={},
        why="the 2022 census count, area and density, the denominators of a per-person figure, 10 records",
    ),
    Aggregate(
        name="population-estimates",
        number=6579,
        years=("2001", "2026"),
        variables={9324: ("populacao_estimada", int)},
        additive=(9324,),
        # As IBGE publishes them (checked 2026-12-06); its states sum to Brazil exactly.
        gaps={"2004": 11_968, "2008": 7_817, "2012": 42_871},
        why="the population of the years with no census count, 5 records",
    ),
)

# A municipality is "Name - UF" in some aggregates and "Name (UF)" in others.
PLACE = re.compile(r"(?P<name>.+?)(?: - (?P<uf>[A-Z]{2})| \((?P<uf2>[A-Z]{2})\))")
NUMBER = re.compile(r"-?\d+(\.\d+)?")


def get(url: str) -> list[dict[str, Any]]:
    """The JSON list at `url`, asked again with a growing wait while the network or IBGE fails."""
    failure = None
    for wait in (0, 5, 15, 30, 60, 120):
        time.sleep(wait)
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                return json.load(response)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            failure = error
            print(f"  {error}; asking again", flush=True)
    sys.exit(f"{url}: {failure}; run again once IBGE answers")


def value(raw: str, kind: type) -> int | float | None:
    """A figure as IBGE writes it: a number, "-" for zero, or one of its signs for no figure
    ("..", "...", "X"), which is None. A number not of its column's kind raises, rather
    than become an empty cell."""
    if raw == "-":
        return kind(0)
    if not NUMBER.fullmatch(raw):
        return None
    return int(raw) if kind is int else float(raw)


def fetch(agg: Aggregate, year: str, places: str) -> list[dict[str, Any]]:
    """Every variable of `agg` in `year`, for `places`: N6[all] (municipalities) or N1[all]."""
    ids = "|".join(map(str, agg.variables))
    return get(f"{API}/{agg.number}/periodos/{year}/variaveis/{ids}?localidades={places}")


def municipalities(agg: Aggregate, year: str) -> dict[str, dict[str, Any]]:
    """One year of `agg`: each municipality's name, state and figures, by its code."""
    found: dict[str, dict[str, Any]] = {}
    for variable in fetch(agg, year, "N6[all]"):
        column, kind = agg.variables[int(variable["id"])]
        for series in variable["resultados"][0]["series"]:
            place = series["localidade"]
            match = PLACE.fullmatch(place["nome"])
            if not match:
                sys.exit(f"{agg.number}: the municipality {place['nome']!r} names no state")
            row = found.setdefault(
                place["id"], {"municipio": match["name"], "uf": match["uf"] or match["uf2"]}
            )
            row[column] = value(series["serie"][year], kind)
    if len(found) * len(agg.variables) > CAP:
        sys.exit(f"{agg.number}: a year has more values than IBGE gives in one request; split it")
    return found


def check(agg: Aggregate, year: str, found: dict[str, dict[str, Any]]) -> None:
    """Stop unless the municipalities add up to IBGE's figure for Brazil: to the rounding
    of each municipality's figure, plus the gap IBGE publishes that year, if any."""
    for variable in fetch(agg, year, "N1[all]"):
        if int(variable["id"]) not in agg.additive:
            continue
        column, kind = agg.variables[int(variable["id"])]
        brazil = value(variable["resultados"][0]["series"][0]["serie"][year], kind)
        figures = [row[column] for row in found.values() if row.get(column) is not None]
        if brazil is None and not figures:
            continue  # not published for that year, for Brazil as for every municipality
        gap = sum(figures) - (brazil or 0)
        if brazil is None or abs(gap - agg.gaps.get(year, 0)) > len(figures) / 2:
            sys.exit(
                f"{agg.number} {year} {column}: the municipalities sum to {sum(figures)}, "
                f"Brazil is {brazil}; a gap IBGE publishes goes in the aggregate's gaps"
            )


def read(agg: Aggregate, years: list[str]) -> pa.Table:
    """The table: one request per year, each checked against Brazil's total."""
    columns: dict[str, list] = {c: [] for c in agg.columns}
    for year in years:
        found = municipalities(agg, year)
        check(agg, year, found)
        for code in sorted(found):
            row = found[code] | {"ano": int(year), "municipio_ibge": code}
            for c in agg.columns:
                columns[c].append(row.get(c))
        print(f"  {year}: {len(found):,} municipalities", flush=True)
    return pa.table(columns)


def card_columns(card: Path) -> list[str]:
    """The `columns` of a card, written `[a, b]` or `a, b`."""
    for line in card.read_text().splitlines()[1:]:
        if line == "---":
            break
        if line.startswith("columns:"):
            return [c.strip() for c in line.split(":", 1)[1].strip().strip("[]").split(",")]
    return []


def put(src: Path, dest: Path) -> None:
    """Copy a description into the library, unless one is there: it may have been edited."""
    if dest.exists():
        if dest.read_bytes() != src.read_bytes():
            print(f"  kept {dest}: differs from {src}, replace it by hand if the table changed")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".{dest.name}.part")
    shutil.copyfile(src, part)
    part.rename(dest)


def build(agg: Aggregate) -> None:
    """Write `agg`'s table unless its file is there, then put its card and the lesson."""
    card = HERE / "tables" / "ibge" / f"{agg.name}.md"
    if not card.is_file():
        sys.exit(f"tables/ibge/{agg.name}.md: no card for data/ibge/{agg.name}/; write it first")
    if card_columns(card) != agg.columns:
        sys.exit(f"tables/ibge/{agg.name}.md: its columns are not {agg.columns}, the ones written")
    folder = LIB / "data" / "ibge" / agg.name
    out = folder / agg.file
    if out.exists():
        print(f"  skip {out.name} (exists)")
    else:
        years = [p["id"] for p in get(f"{API}/{agg.number}/periodos")]
        if (years[0], years[-1]) != agg.years:
            sys.exit(
                f"{agg.number} now covers {years[0]} to {years[-1]}, not {agg.years[0]} to "
                f"{agg.years[1]}: change its years here, and its card's period, files and figures"
            )
        table = read(agg, years)
        folder.mkdir(parents=True, exist_ok=True)
        part = out.with_name(f".{out.name}.part")
        pq.write_table(table, part, compression="zstd")
        part.rename(out)
        print(f"  wrote {out.name}: {table.num_rows:,} rows")
    put(card, folder / "README.md")
    put(HERE / "lessons" / "ibge.md", LIB / "lessons" / "ibge.md")


if __name__ == "__main__":
    for aggregate in AGGREGATES:
        print(f"== {aggregate.name} (table {aggregate.number}): {aggregate.why}", flush=True)
        build(aggregate)
