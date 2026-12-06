---
source: IBGE (Brazilian Institute of Geography and Statistics), SIDRA table 5938
row: one municipality in one year: its GDP, and its gross value added by sector
place: Brazil
period: 2002 to 2023
files: municipal-gdp-2002-2023.parquet
columns: [ano, municipio_ibge, municipio, uf, pib, impostos_liquidos, vab, vab_agropecuaria, vab_industria, vab_servicos, vab_administracao_publica]
made_by: connectors/ibge.py in the task-swarm repository, from IBGE's aggregates API
checked: every year and column, the municipalities sum to IBGE's figure for Brazil to rounding (ibge.py stops otherwise)
lesson: lessons/ibge.md
---

# IBGE: GDP of each municipality, 2002 to 2023

IBGE's municipal GDP (*PIB dos Municípios*, reference 2010), at current prices: the size
of a local economy, and how much of it is farming, industry, services and public
administration. Aggregate 5938 of SIDRA, read through
`https://servicodados.ibge.gov.br/api/v3/agregados/5938`; IBGE last changed it on
2025-12-19, when it added 2023. A municipality is a place, never a company: nothing
here is keyed by CNPJ.

## `municipal-gdp-2002-2023.parquet`: 122,540 rows, 3.5 MB

| Column | Meaning |
|---|---|
| `ano` | The year |
| `municipio_ibge`, `municipio`, `uf` | IBGE's 7-digit code of the municipality, its name and its state |
| `pib` | GDP at current prices (variable 37), in **thousands of reais** |
| `impostos_liquidos` | Taxes on products, net of subsidies (543): `pib` is `vab` plus this |
| `vab` | Gross value added, all sectors (498) |
| `vab_agropecuaria`, `vab_industria` | Of `vab`: farming, forestry and fishing (513); industry (517) |
| `vab_servicos` | Of `vab`: services, public administration left out (6575) |
| `vab_administracao_publica` | Of `vab`: public administration, defence, public education and health, social security (525) |

The shares IBGE publishes in the same aggregate (of the state's GDP, of Brazil's, of
`vab`) are left out: each is a division of the columns here.

## What to know before trusting a number from it

- **2022 and 2023 have `pib` only**: IBGE publishes no breakdown for them in this
  aggregate, so every other figure column is empty in those two years.
- **Current prices**: a rise from one year to the next is inflation as much as growth.
  Brazil's total went from 7,609,597,008 (thousand reais) in 2020 to 9,012,142,031 in
  2021 and 10,943,345,420 in 2023. *Summed from the file, 2026-12-06.*
- **The table has every one of today's 5,570 municipalities in every year**, empty
  before the municipality existed: ten are empty in 2002 to 2004, six in 2005 to 2008,
  five in 2009 to 2012 (Mojuí dos Campos, Pescaria Brava, Balneário Rincão, Pinto
  Bandeira and Paraíso das Águas, which have figures from 2013). A fall in a
  municipality's GDP the year a neighbour appears is likely the split, not a slump.
- Boa Esperança do Norte (MT, `5101837`) is not in this table: IBGE counts it from
  2025, in `data/ibge/population-estimates/`.
