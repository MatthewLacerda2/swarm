---
source: Anatel (National Telecommunications Agency)
row: one internet provider (a CNPJ), at the last month of 2026 it reported
place: Brazil
period: 2026-01 to 2026-09
files: broadband-providers-2026.parquet
columns: [ano, cnpj, mes_referencia, empresa, grupo_economico, porte_prestadora, acessos, acessos_empresas, acessos_fibra, municipios, ufs, uf_principal, municipio_principal, acessos_2026_01]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22, from data/anatel/broadband-by-municipality/
checked: every CNPJ is in the CNPJ register, 2026-11-22
lesson: lessons/anatel.md
---

# Anatel: fixed broadband providers, 2026

One row per internet provider, with its fixed broadband connections at the last month of
2026 it reported to Anatel, the telecom regulator. Made from
`data/anatel/broadband-by-municipality/`, which has them per municipality and month.

## `broadband-providers-2026.parquet`: 12,429 rows

| Column | Meaning |
|---|---|
| `ano` | 2026 |
| `cnpj`, `empresa`, `grupo_economico` | The provider. `grupo_economico` is `OUTROS` for almost all small ones. `cnpj` joins to `cnpj` in `data/receita-cnpj/establishment-keys/` |
| `porte_prestadora` | Anatel's size class: `Grande Porte` (8 providers) or `Pequeno Porte` |
| `mes_referencia` | The month (1 to 9) the figures are from: 9 for 10,054 providers, earlier for 2,375 |
| `acessos` | Connections in that month |
| `acessos_empresas` | Of those, connections sold to companies (Pessoa Jurídica) |
| `acessos_fibra` | Of those, connections by optical fibre |
| `municipios`, `ufs` | In how many municipalities and states it has connections |
| `uf_principal`, `municipio_principal` | Where it has the most |
| `acessos_2026_01` | Its connections in January 2026, to measure growth. Empty for 2,320 that did not report in January |

## What to know before trusting a number from it

- Providers are at different months (`mes_referencia`): a sum of `acessos` over providers
  is not the total of any one month.
