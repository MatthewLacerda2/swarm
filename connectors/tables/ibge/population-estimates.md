---
source: IBGE (Brazilian Institute of Geography and Statistics), SIDRA table 6579
row: one municipality in one year: IBGE's estimate of its resident population
place: Brazil
period: 2001 to 2026
files: population-estimates-2001-2026.parquet
columns: [ano, municipio_ibge, municipio, uf, populacao_estimada]
made_by: connectors/ibge.py in the task-swarm repository, from IBGE's aggregates API
checked: each year, the municipalities sum to IBGE's figure for Brazil, but for three years IBGE publishes apart (below; ibge.py stops otherwise)
lesson: lessons/ibge.md
---

# IBGE: yearly population estimates of each municipality, 2001 to 2026

IBGE's estimate of the resident population of each municipality, on 1 July of each
year: the population of a year with no census count. Aggregate 6579 of SIDRA, read
through `https://servicodados.ibge.gov.br/api/v3/agregados/6579`; IBGE last changed it
on 2026-08-28, when it added 2025 and 2026. A municipality is a place, never a company:
nothing here is keyed by CNPJ.

## `population-estimates-2001-2026.parquet`: 122,562 rows, 0.8 MB

| Column | Meaning |
|---|---|
| `ano` | The year: 2001 to 2026, **without 2007, 2010, 2022 and 2023** |
| `municipio_ibge`, `municipio`, `uf` | IBGE's 7-digit code of the municipality, its name and its state |
| `populacao_estimada` | The estimate (variable 9324), people |

## What to know before trusting a number from it

- **No estimate for 2007, 2010, 2022 or 2023**, years of a census or a count. For
  2022, `data/ibge/census-population-and-area/` has the census count.
- **The series breaks across the 2022 census**: Brazil is 213,317,639 in 2021,
  212,583,750 in 2024 and 214,211,951 in 2026, and the census counted 203,080,756 in
  2022. Compare years on the same side of 2022; a growth rate from 2021 to 2024 says
  nothing. *Summed from the file, 2026-12-06.*
- **Three years do not add up**: IBGE's municipalities sum to more than its own figure
  for Brazil by 11,968 people in 2004, 7,817 in 2008 and 42,871 in 2012, while its
  states sum to Brazil exactly. For a state or Brazil in those years, ask IBGE for that
  level rather than summing this table. *Checked against the API, 2026-12-06.*
- **Every one of today's 5,571 municipalities is in every year**, empty before IBGE
  counts it: eleven in 2001 to 2003, down to Boa Esperança do Norte (MT, `5101837`)
  alone from 2012 to 2024. A fall in a municipality's estimate the year a neighbour
  appears is likely the split.
