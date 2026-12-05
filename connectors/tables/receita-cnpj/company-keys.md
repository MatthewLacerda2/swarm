---
source: Receita Federal (CNPJ register)
row: one company (`cnpj_basico`, the first 8 characters of a CNPJ), open or closed
place: Brazil
period: 2026-11-16
files: company-keys-2026-11.parquet
columns: [cnpj_basico, estabelecimentos, estabelecimentos_ativos, cnae_principal_matriz, uf_matriz]
made_by: connectors/build_chaves.py in the task-swarm repository, 2026-11-24, from data/receita-cnpj/establishment-keys/
checked: not against another source
lesson: none
---

# CNPJ register: one row per company, with its establishments counted

Made from `data/receita-cnpj/establishment-keys/`, which says how to join a large table
without loading it all.

## `company-keys-2026-11.parquet`: 71,068,585 rows, 474 MB

`cnpj_basico`, `estabelecimentos` and `estabelecimentos_ativos` (integers: its
establishments, and those active), `cnae_principal_matriz` and `uf_matriz` (the main
activity and the state of its head office; empty when the register has no head office
for it).
