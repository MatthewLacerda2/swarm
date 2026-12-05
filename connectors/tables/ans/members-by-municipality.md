---
source: ANS (National Supplementary Health Agency)
row: one operator in one municipality, for one kind of cover and one kind of contract, in one month
place: Brazil
period: 2026-09
files: members-by-municipality-2026-09.parquet
columns: [mes, registro_ans, cnpj, uf, municipio_ibge6, municipio, cobertura, contratacao, beneficiarios, aderidos_no_mes, cancelados_no_mes]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: not against another source; its totals were counted from the file, 2026-11-22
lesson: lessons/ans.md
---

# ANS: health-plan members per operator and municipality, September 2026

How many members (beneficiários) each operator has in each municipality, by kind of
cover and kind of contract, from ANS's consolidated members file for September 2026.

## `members-by-municipality-2026-09.parquet`: 438,187 rows

`mes`, `registro_ans`, `cnpj`, `uf`, `municipio_ibge6` (IBGE's code without the last
digit), `municipio`, `cobertura` (`Médico-hospitalar` or `Odontológico`), `contratacao`
(individual, company or association contract), `beneficiarios`, `aderidos_no_mes`,
`cancelados_no_mes`. The municipality is where the member lives.

## What to know before trusting a number from it

- Totals: 53.1 M medical members and 37.4 M dental-only in September 2026. *Counted on
  2026-11-22.*
