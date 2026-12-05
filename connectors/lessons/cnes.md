# CNES: health establishments, what to know before trusting a number

What is true of every table in `data/cnes/`, made from the Ministry of Health's national
register of health establishments (CNES): hospitals, clinics, laboratories, pharmacies,
health posts, public and private. The file is
ftp://ftp.datasus.gov.br/cnes/BASE_DE_DADOS_CNES_202610.ZIP (748 MB, published
2026-11-15; downloaded 2026-11-22); a new one comes out every month. Use that URL as the
`source` and October 2026 as the date.

- The tables join on `co_unidade`, or `cnes`, the 7-digit public code.
- **Left out on purpose:** the 171,390 establishments registered to a person and not a
  company (mostly a doctor's or dentist's own office), and for the rest street lines,
  phones, e-mails, CPFs and every row about a named professional. Staff are counts only.
- A company with several establishments has several rows; group by
  `cnpj_proprio_ou_mantenedora`, or by its first 8 characters for the whole company.
- Records are kept by each establishment and its city's health office; some are years
  out of date (see `atualizado_em` in `data/cnes/establishments/`).
- Not converted: services offered, teams, working hours per professional.
