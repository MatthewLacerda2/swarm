---
source: Receita Federal (CNPJ register)
row: one main activity code (CNAE) in one state: its active establishments and companies
place: Brazil
period: 2026-11-16
files: active-by-activity-and-state-2026-11.parquet
columns: [cnae_principal, uf, estabelecimentos_ativos, empresas_ativas]
made_by: connectors/build_chaves.py in the task-swarm repository, 2026-11-24, from data/receita-cnpj/establishment-keys/
checked: not against another source
lesson: none
---

# CNPJ register: active establishments and companies per activity and state

"How many active establishments does the register have in activity X" is answered here
in a second. Made from `data/receita-cnpj/establishment-keys/`.

## `active-by-activity-and-state-2026-11.parquet`: 31,455 rows, 0.2 MB

`cnae_principal` (7 digits), `uf`, `estabelecimentos_ativos`, `empresas_ativas`
(integers). Sum over `uf` for Brazil; `empresas_ativas` summed over states counts a
company once per state it is active in.
