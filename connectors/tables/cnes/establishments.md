---
source: CNES (Ministry of Health, published by DATASUS)
row: one health establishment of a legal entity, with totals of its beds, equipment and staff
place: Brazil
period: 2026-10
files: establishments-2026-10.parquet
columns: [co_unidade, cnes, cnpj, cnpj_mantenedora, cnpj_proprio_ou_mantenedora, razao_social, nome_fantasia, bairro, cep, municipio_ibge6, municipio, uf, co_tipo_unidade, tipo_unidade, co_natureza_juridica, natureza_juridica, gestao, motivo_desabilitacao, latitude, longitude, site, atualizado_em, leitos, leitos_sus, equipamentos, equipamentos_imagem, profissionais, medicos, enfermeiros]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: 352,976 of its 352,988 distinct CNPJs are in the CNPJ register (293,011 active there), 2026-11-22
lesson: lessons/cnes.md
---

# CNES: every health establishment in Brazil with beds, equipment and staff, October 2026

One row per establishment in the national register of health establishments, with its
beds (`data/cnes/beds/`), its equipment (`data/cnes/equipment/`) and how many
professionals work there. **Start here.**

## `establishments-2026-10.parquet`: 472,204 rows

| Column | Meaning |
|---|---|
| `co_unidade`, `cnes` | The establishment's keys |
| `cnpj` | Its own CNPJ. Empty for 120,669 that belong to a keeper, e.g. a city hall's health posts |
| `cnpj_mantenedora` | The keeper's CNPJ, where there is one |
| `cnpj_proprio_ou_mantenedora` | `cnpj` if there is one, else the keeper's. Joins to `cnpj` in `data/receita-cnpj/establishment-keys/` |
| `razao_social`, `nome_fantasia` | Names |
| `bairro`, `cep`, `municipio`, `uf`, `municipio_ibge6` | Where it is (`municipio_ibge6`: IBGE's code without the last digit) |
| `latitude`, `longitude` | Numbers; present in 439,235 rows |
| `tipo_unidade`, `co_tipo_unidade` | Kind: CONSULTORIO ISOLADO, CLINICA/CENTRO DE ESPECIALIDADE, FARMACIA, HOSPITAL GERAL (5,573 in operation with beds, 443,147 beds), HOSPITAL ESPECIALIZADO, … |
| `natureza_juridica`, `co_natureza_juridica` | Legal nature. First digit of the code: `1` public administration, `2` business, `3` non-profit |
| `gestao` | Who manages it in the public system: `M` city (447,917), `E` state, `D` both, `S` none |
| `motivo_desabilitacao` | **Not empty = the establishment is deactivated** (84,669 rows). Filter `motivo_desabilitacao is null` for the 387,535 in operation |
| `leitos`, `leitos_sus` | Beds in all, and beds available to the public system (SUS) |
| `equipamentos`, `equipamentos_imagem` | Pieces of equipment in all, and imaging equipment (X-ray, ultrasound, CT, MRI) |
| `profissionais`, `medicos`, `enfermeiros` | Distinct professionals tied to the establishment; of those, physicians (occupation code 225…) and nurses (2235…) |
| `site`, `atualizado_em` | Declared site; date the record was last updated |

## What to know before trusting a number from it

- In operation: 543,759 beds, of which 212,650 in public establishments, 138,787 in
  businesses and 192,322 in non-profits. *Counted on 2026-11-22.*
- **A professional who works in three places is counted in each.** Summing
  `profissionais` over establishments (6.49 M) counts jobs, not people.
