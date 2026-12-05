# Connectors

Scripts that turn files published by Brazilian regulators into Parquet tables with one
row per company or establishment, keyed by CNPJ. The tables go into the data library, the
folder a run receives with `--data`, so agents start from official figures (beds of a
hospital, subscribers of an internet provider, rooms of a hotel) and not from a web search.

Only the code and the description of each table are here. The downloaded files and the
tables stay out of the repository.

| Script | What it does |
|---|---|
| `download_big.sh` | Anatel's fixed-broadband zip (about 1 GB) and the CNES zip (about 750 MB). Resumable |
| `download_ans_benef.sh` | ANS beneficiaries, one zip per state, for a month given as `2026_09`. Resumable |
| `convert.py` | Raw files to Parquet, one step per source: `anp`, `anatel`, `cadastur`, `ans`, `cnes`. A file that exists is skipped, and a file only gets its final name once it is whole, so it is safe to run again after an interruption |
| `build_chaves.py` | A slim copy of the CNPJ register (key columns only) that makes the joins fast |

The small files (ANP's CSV, Cadastur's XLSX, ANS's operator list and statements) are
fetched with one `curl` each; the address is in each source's description.

## Tables

Each table goes where the library's convention puts it, `data/<source>/<table>/` (the
convention in full: `task-swarm library check --help`). Its description is
`tables/<source>/<table>.md`, which opens with the table's card; the scripts copy it into
the table's folder as its README.md. What is true of every table of a source is its
lesson, `lessons/<source>.md`, which `convert.py` copies to the library's `lessons/`. A
README.md or a lesson the library already has is never overwritten: it may have been
edited since. `tests/test_connectors.py` holds every card and lesson here to the library's
check.

| Table | Source | One row is | Measures |
|---|---|---|---|
| [`data/anp/fuel-stations/`](tables/anp/fuel-stations.md) | ANP | a fuel station | none: the brand it carries and when it was authorised |
| [`data/anatel/broadband-by-municipality/`](tables/anatel/broadband-by-municipality.md) | Anatel | a provider in a municipality in a month | fixed broadband subscribers, of which companies and fibre |
| [`data/anatel/broadband-providers/`](tables/anatel/broadband-providers.md) | Anatel | an internet provider | fixed broadband subscribers, and where |
| [`data/cadastur/lodging/`](tables/cadastur/lodging.md) | Ministry of Tourism | a lodging establishment | rooms and beds |
| [`data/ans/operators/`](tables/ans/operators.md) | ANS | a health-plan operator | members, revenue, expenses |
| [`data/ans/members-by-municipality/`](tables/ans/members-by-municipality.md) | ANS | an operator in a municipality, by cover and contract | members, joined and cancelled |
| [`data/ans/financial-statements/`](tables/ans/financial-statements.md) | ANS | an account of an operator's statement in a quarter | balances |
| [`data/cnes/establishments/`](tables/cnes/establishments.md) | DATASUS | a health establishment | beds, equipment, staff |
| [`data/cnes/beds/`](tables/cnes/beds.md) | DATASUS | a kind of bed in an establishment | beds |
| [`data/cnes/equipment/`](tables/cnes/equipment.md) | DATASUS | a kind of equipment in an establishment | pieces of equipment |
| [`data/receita-cnpj/establishment-keys/`](tables/receita-cnpj/establishment-keys.md) | Receita Federal | an establishment | none: keys for joining |
| [`data/receita-cnpj/company-keys/`](tables/receita-cnpj/company-keys.md) | Receita Federal | a company | establishments |
| [`data/receita-cnpj/active-by-activity-and-state/`](tables/receita-cnpj/active-by-activity-and-state.md) | Receita Federal | an activity in a state | active establishments and companies |

Lessons: [`anatel`](lessons/anatel.md), [`ans`](lessons/ans.md), [`cnes`](lessons/cnes.md).
Each description gives the source address, the date of the file, the columns, what was
checked against the CNPJ register and what to know before trusting a number from it.

## Running

    export REGULATORS_DIR=/path/to/regulators   # gets raw/ and tmp/
    export LIBRARY=/path/to/library             # the library's root: gets data/ and lessons/
    ./download_big.sh
    ./download_ans_benef.sh 2026_09
    uv run --with duckdb --with openpyxl --with pyarrow python -I convert.py
    uv run --with duckdb python -I build_chaves.py
    task-swarm library check --write "$LIBRARY"

`LIBRARY` replaces `LIBRARY_DATA`, which named the library's `data/` folder; both scripts
stop if `LIBRARY_DATA` is still set. `build_chaves.py` reads the CNPJ register's
establishments at `$LIBRARY/data/receita-cnpj/establishments/*.parquet`, which these
scripts do not make. The last line writes the library's list of tables, once every card
passes.

File names carry the month of the data. To add a month, download it, change the names in
`convert.py` and the card's `period`, `files` and figures here, and replace the card in
the library by hand: the scripts never overwrite one.

## Personal data

The raw files hold phone numbers, e-mail addresses, street lines, names of responsible
persons and some CPFs. `convert.py` leaves all of those out of every table, and keeps
only establishments that are legal entities where the source mixes them with
individuals. Keep `raw/` out of any folder handed to a run.
