---
source: Anatel (National Telecommunications Agency)
row: one internet provider in one municipality in one month: its fixed broadband connections
place: Brazil
period: 2026-01 to 2026-09
files: broadband-by-municipality-2026.parquet
columns: [ano, mes, cnpj, empresa, grupo_economico, porte_prestadora, uf, municipio, municipio_ibge, acessos, acessos_empresas, acessos_fibra]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: every CNPJ is in the CNPJ register, 2026-11-22
lesson: lessons/anatel.md
---

# Anatel: fixed broadband connections per provider, municipality and month, 2026

How many fixed broadband connections (acessos) each internet provider has in each
municipality, as providers report to Anatel, the telecom regulator. January to September
2026. `data/anatel/broadband-providers/` has one row per provider, made from this table.

## `broadband-by-municipality-2026.parquet`: 810,758 rows

| Column | Meaning |
|---|---|
| `ano`, `mes` | The year and month (1 to 9) |
| `cnpj`, `empresa`, `grupo_economico` | The provider. `cnpj` joins to `cnpj` in `data/receita-cnpj/establishment-keys/` |
| `porte_prestadora` | Anatel's size class: `Grande Porte` or `Pequeno Porte` |
| `uf`, `municipio`, `municipio_ibge` | Where the connections are (`municipio_ibge`: IBGE's 7-digit code) |
| `acessos` | Connections in that month |
| `acessos_empresas`, `acessos_fibra` | Of those, sold to companies (Pessoa Jurídica), and by optical fibre. Empty where there are none |

## What to know before trusting a number from it

- Brazil total: 55.8 M connections in January 2026, 58.2 M in September among those who
  reported that month. *Counted from the file on 2026-11-22.*
