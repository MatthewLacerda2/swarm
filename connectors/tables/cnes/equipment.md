---
source: CNES (Ministry of Health, published by DATASUS)
row: one kind of equipment in one health establishment of a legal entity
place: Brazil
period: 2026-10
files: equipment-2026-10.parquet
columns: [co_unidade, cnes, co_equipamento, equipamento, tipo_equipamento, existentes, em_uso]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: not against another source
lesson: lessons/cnes.md
---

# CNES: equipment per kind and health establishment, October 2026

The equipment of each establishment in `data/cnes/establishments/`, one row per kind of
equipment. Its sum per establishment is that table's `equipamentos`; the rows whose
`tipo_equipamento` is `DIAGNOSTICO POR IMAGEM` sum to `equipamentos_imagem`.

## `equipment-2026-10.parquet`: 1,078,114 rows

`co_unidade`, `cnes` (the establishment), `co_equipamento` and `equipamento` (the kind of
equipment), `tipo_equipamento` (its group), `existentes` (pieces in all), `em_uso` (in use).
