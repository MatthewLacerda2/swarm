---
source: CNES (Ministry of Health, published by DATASUS)
row: one kind of bed in one health establishment of a legal entity
place: Brazil
period: 2026-10
files: beds-2026-10.parquet
columns: [co_unidade, cnes, co_leito, leito, tipo_leito, leitos_existentes, leitos_sus]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: not against another source
lesson: lessons/cnes.md
---

# CNES: beds per kind and health establishment, October 2026

The beds of each establishment in `data/cnes/establishments/`, one row per kind of bed.
Their sum per establishment is that table's `leitos` and `leitos_sus`.

## `beds-2026-10.parquet`: 60,995 rows

`co_unidade`, `cnes` (the establishment), `co_leito` and `leito` (the bed's speciality),
`tipo_leito`, `leitos_existentes` (beds in all), `leitos_sus` (beds available to the
public system).
