---
source: Receita Federal (CNPJ register)
row: one establishment (a CNPJ of 14 characters), open or closed
place: Brazil
period: 2026-11-16
files: establishment-keys-2026-11.parquet
columns: [cnpj, cnpj_basico, matriz_filial, situacao_cadastral, cnae_principal, uf, municipio]
made_by: connectors/build_chaves.py in the task-swarm repository, 2026-11-24, from data/receita-cnpj/establishments/
checked: nothing filtered out: every row of the register's establishments, 74,373,417
lesson: none
---

# CNPJ register, key columns only: the table to join against

A slim copy of the register's establishments (`data/receita-cnpj/establishments/`, Receita
Federal's release of 2026-11-16) made so that nobody has to read the full register (74
million rows, 20 columns) just to check a list of CNPJs. **If you need to know whether
CNPJs exist, are active, or what activity they declare, use this table and do not build
your own copy.** Same rows, fewer columns. For the source and date of anything taken from
here, cite the register as its README says.

## `establishment-keys-2026-11.parquet`: 74,373,417 rows, 930 MB

All columns are text: `cnpj`, `cnpj_basico` (the company: the first 8 characters),
`matriz_filial` (`1` head office, `2` branch), `situacao_cadastral` (`02` = active; the
other codes are in the register's README), `cnae_principal` (7 digits), `uf`, `municipio`
(Receita's code, not IBGE's: names are in the register's table of municipalities).

`data/receita-cnpj/company-keys/` has one row per company, and
`data/receita-cnpj/active-by-activity-and-state/` the counts of active establishments and
companies per activity and state, both made from this table.

## How to join without loading it all

Put your own table of CNPJs in DuckDB and join it to
`read_parquet('.../establishment-keys-2026-11.parquet')`; DuckDB reads the big file as a
stream and keeps only your table in memory. A left join from your table keeps the CNPJs
that are not in the register, which is one of the things to count.

For anything else (names, dates, postcode, secondary activities, company size, Simples)
go to the full register.
