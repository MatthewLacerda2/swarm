"""A slim copy of the CNPJ register for joins: one row per establishment, key columns only.

    uv run --with duckdb python -I build_chaves.py

Reads the register's establishment files, estabelecimentos_*.parquet, in the library's
data/receita-cnpj/establishments/, which these scripts do not make, and writes three
tables next to them: establishment-keys, company-keys and active-by-activity-and-state.
Once a table's file is there, its folder gets its README.md, the card and description in
tables/receita-cnpj/ next to this script, unless it has one. Skips files that exist. LIBRARY is the library's root, the folder a
run is given with --data (default ./library); REGULATORS_DIR holds tmp/ for DuckDB's
scratch files (default ./regulators).
"""

import os
import shutil
import sys
from pathlib import Path

import duckdb

if "LIBRARY_DATA" in os.environ:
    sys.exit("LIBRARY_DATA is gone: set LIBRARY to the library's root, the folder holding data/")
HERE = Path(__file__).resolve().parent
LIB = Path(os.environ.get("LIBRARY", "library")).resolve()
TMP = Path(os.environ.get("REGULATORS_DIR", "regulators")).resolve() / "tmp"
con = duckdb.connect()
con.execute("set memory_limit='6GB'")
con.execute(f"set temp_directory='{TMP}/duckdb'")
con.execute("set preserve_insertion_order=false")


def card(name: str) -> Path:
    return HERE / "tables" / "receita-cnpj" / f"{name}.md"


def table(name: str) -> Path:
    """data/receita-cnpj/<name>/. Stops at once when the table has no card in tables/."""
    if not card(name).is_file():
        sys.exit(f"tables/receita-cnpj/{name}.md: no card for the table {name}; write it first")
    return LIB / "data" / "receita-cnpj" / name


def describe(folder: Path) -> None:
    """Put the table's card in its folder once its file is there, unless it has one."""
    readme = folder / "README.md"
    if readme.exists():
        if readme.read_bytes() != card(folder.name).read_bytes():
            print(
                f"kept {readme}: differs from {card(folder.name)}, replace it by hand if the table changed"
            )
        return
    part = folder / ".README.md.part"
    shutil.copyfile(card(folder.name), part)
    part.rename(readme)


def write(sql: str, out: Path) -> None:
    """Run a query into a Parquet file under a hidden temporary name, then put its card."""
    if out.exists():
        print("skip", out.name)
    else:
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(f".{out.name}.part")
        part.unlink(missing_ok=True)
        con.execute(f"copy ({sql}) to '{part}' (format parquet, compression zstd)")
        part.rename(out)
        print(out.name, con.execute(f"select count(*) from '{out}'").fetchall()[0][0])
    describe(out.parent)


src = f"'{LIB}/data/receita-cnpj/establishments/estabelecimentos_*.parquet'"
keys = table("establishment-keys") / "establishment-keys-2026-11.parquet"
active = table("active-by-activity-and-state") / "active-by-activity-and-state-2026-11.parquet"
companies = table("company-keys") / "company-keys-2026-11.parquet"
print(con.execute(f"describe select * from {src}").fetchall())
write(
    f"select cnpj, cnpj_basico, matriz_filial, situacao_cadastral, cnae_principal, uf, municipio from {src}",
    keys,
)
write(
    f"""select cnae_principal, uf, count(*) as estabelecimentos_ativos,
                 count(distinct cnpj_basico) as empresas_ativas
          from '{keys}' where situacao_cadastral = '02' group by all""",
    active,
)
write(
    f"""select cnpj_basico, count(*) as estabelecimentos,
                 count(*) filter (situacao_cadastral = '02') as estabelecimentos_ativos,
                 any_value(cnae_principal) filter (matriz_filial = '1') as cnae_principal_matriz,
                 any_value(uf) filter (matriz_filial = '1') as uf_matriz
          from '{keys}' group by 1""",
    companies,
)
