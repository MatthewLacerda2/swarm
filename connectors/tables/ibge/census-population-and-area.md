---
source: IBGE (Brazilian Institute of Geography and Statistics), SIDRA table 4714
row: one municipality: its population counted by the 2022 census, its area and density
place: Brazil
period: 2022
files: census-population-and-area-2022.parquet
columns: [ano, municipio_ibge, municipio, uf, populacao, area_km2, densidade]
made_by: connectors/ibge.py in the task-swarm repository, from IBGE's aggregates API
checked: the municipalities' population sums to IBGE's figure for Brazil (ibge.py stops otherwise)
lesson: lessons/ibge.md
---

# IBGE: 2022 census population, area and density of each municipality

The resident population the 2022 census counted in each municipality, with its area and
density: the denominators of a figure per person or per km². Aggregate 4714 of SIDRA,
read through `https://servicodados.ibge.gov.br/api/v3/agregados/4714`; IBGE last
changed it on 2026-05-07. A municipality is a place, never a company: nothing here is
keyed by CNPJ.

## `census-population-and-area-2022.parquet`: 5,570 rows, 0.1 MB

| Column | Meaning |
|---|---|
| `ano` | 2022 in every row |
| `municipio_ibge`, `municipio`, `uf` | IBGE's 7-digit code of the municipality, its name and its state |
| `populacao` | Residents counted by the census (variable 93), people |
| `area_km2` | The municipality's area (6318), km², three decimals |
| `densidade` | `populacao` over `area_km2` (614), people per km², as IBGE rounds it |

## What to know before trusting a number from it

- Brazil: 203,080,756 people, the sum of the municipalities. *Summed from the file,
  2026-12-06.* From 833 people to 11,451,999 (São Paulo).
- **The areas do not add up to Brazil's**: the municipalities sum to 8,497,331.9 km²,
  IBGE's figure for Brazil is 8,510,417.8 km², so about 13,000 km² are in no
  municipality. *Checked against the API, 2026-12-06.*
- **A census count, not an estimate**: for another year, or a population IBGE has
  revised since, see `data/ibge/population-estimates/` (it has no 2022).
- Boa Esperança do Norte (MT, `5101837`), which IBGE counts from 2025, is not here.
