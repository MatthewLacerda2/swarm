# ANS: health plans, what to know before trusting a number

What is true of every table in `data/ans/`, made from the files of ANS, the health-plan
regulator, all under https://dadosabertos.ans.gov.br/FTP/PDA/ (downloaded 2026-11-22):

- `operadoras_de_plano_de_saude_ativas/Relatorio_cadop.csv` (dated 2026-11-19): the active operators;
- `informacoes_consolidadas_de_beneficiarios-024/202609/` (September 2026, published 2026-11-05): members;
- `demonstracoes_contabeis/2025/` and `/2026/` (six quarters, 1T2025 to 2T2026): accounting statements.

Use the folder's URL as the `source`, with the date of the file used.

- Operators are keyed by `registro_ans` (6 characters) in every table. `cnpj` joins to
  `cnpj` in `data/receita-cnpj/establishment-keys/`.
- **Revenue here is reported, not estimated**: statements are the operators' own filings,
  which they must file every quarter, as ANS publishes them, not audited here.
- The members table has 887 operators, the operators table only the 1,101 active on
  2026-11-19; a few members belong to operators since cancelled.
- **Left out on purpose:** street lines, phones, e-mails and the name of each operator's
  representative.
