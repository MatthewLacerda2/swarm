---
source: ANS (National Supplementary Health Agency)
row: one active health-plan or dental-plan operator, with its members and main accounting figures
place: Brazil
period: 2025-01 to 2026-11-19
files: operators-2026-11.parquet
columns: [registro_ans, cnpj, razao_social, nome_fantasia, modalidade, municipio, uf, cep, regiao_de_comercializacao, data_registro_ans, beneficiarios_medico_2026_09, beneficiarios_odonto_2026_09, municipios_com_beneficiarios, receita_2025, contraprestacoes_2025, despesa_2025, eventos_assistenciais_2025, ativo_2025_12, patrimonio_liquido_2025_12, receita_2026_1sem]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22, from the register of active operators, data/ans/members-by-municipality/ and data/ans/financial-statements/
checked: every CNPJ is in the CNPJ register (1,101 of 1,101), 2026-11-22
lesson: lessons/ans.md
---

# ANS: health-plan operators with members and revenue, 2025 and 2026

Every active health-plan and dental-plan operator in Brazil, from ANS, the regulator:
who it is (the register of 2026-11-19), how many members it had in September 2026
(`data/ans/members-by-municipality/`), and the main figures of its statements for 2025
and the first half of 2026 (`data/ans/financial-statements/`). **Start here.**

## `operators-2026-11.parquet`: 1,101 rows

| Column | Meaning |
|---|---|
| `registro_ans`, `cnpj`, `razao_social`, `nome_fantasia` | The operator |
| `modalidade` | Kind: Cooperativa Médica 262, Medicina de Grupo 251, Administradora de Benefícios 181, Autogestão 141, Odontologia de Grupo 138, Cooperativa odontológica 88, Filantropia 33, Seguradora Especializada em Saúde 7 |
| `municipio`, `uf`, `cep` | Head office |
| `regiao_de_comercializacao`, `data_registro_ans` | Where it sells, ANS's code: `1` national or three or more large states, `2` São Paulo state or several states, `3` one state, `4` one of six large capitals, `5` a group of municipalities, `6` one municipality (504 operators are `5`); and the date registered |
| `beneficiarios_medico_2026_09` | Members with medical cover, September 2026. Empty for 436 operators (dental only, or benefit administrators) |
| `beneficiarios_odonto_2026_09` | Members with dental-only cover |
| `municipios_com_beneficiarios` | In how many municipalities it has members |
| `receita_2025` | Total revenue in 2025, in reais (account `3`, RECEITAS). Empty for 104 operators with no 4T2025 statement |
| `contraprestacoes_2025` | Of that, plan premiums net (account `311`) |
| `despesa_2025`, `eventos_assistenciais_2025` | Total expenses (account `4`) and care costs paid (account `41`) |
| `ativo_2025_12`, `patrimonio_liquido_2025_12` | Assets (account `1`) and equity (account `25`) on 2025-12-31 |
| `receita_2026_1sem` | Revenue from January to June 2026 (account `3` in 2T2026) |

## What to know before trusting a number from it

- R$ 388.2 billion in 2025 revenue across the 997 active operators with statements,
  R$ 341.2 billion of it premiums. *Counted on 2026-11-22.* Largest by revenue: Bradesco
  Saúde (R$ 43.3 bn), Sul América (36.4), Amil (31.7).
