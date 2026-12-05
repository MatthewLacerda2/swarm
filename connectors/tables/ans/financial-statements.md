---
source: ANS (National Supplementary Health Agency)
row: one account of one operator's accounting statement in one quarter
place: Brazil
period: 2025-01 to 2026-06
files: financial-statements-*.parquet
columns: [trimestre_inicio, registro_ans, conta, descricao, saldo_inicial, saldo_final]
made_by: connectors/convert.py in the task-swarm repository, 2026-11-22
checked: on one operator across 3T2025, 4T2025 and 2T2026, each quarter starts where the last ended
lesson: lessons/ans.md
---

# ANS: health-plan operators' accounting statements, 1T2025 to 2T2026

Every account of every operator's quarterly statement, as operators file them with ANS.
One file per quarter, `financial-statements-2025-q1.parquet` to
`financial-statements-2026-q2.parquet`, 0.70 to 0.93 M rows each.

`trimestre_inicio` (date: the quarter's first day), `registro_ans`, `conta` (account
code: each extra digit is a level down, `3` > `31` > `311`), `descricao`,
`saldo_inicial`, `saldo_final` (reais).

## What to know before trusting a number from it

- **Revenue and expense accounts (`3`, `4`) accumulate through the year** and start again
  in January: `saldo_final` of the fourth quarter is the whole year, and a single
  quarter's revenue is `saldo_final` minus `saldo_inicial`. Asset and liability accounts
  (`1`, `2`) are balances on the last day.
