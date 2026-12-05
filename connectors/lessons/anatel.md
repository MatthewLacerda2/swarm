# Anatel: fixed broadband, what to know before trusting a number

What is true of every table in `data/anatel/`, all made from Anatel's fixed-broadband file
(https://www.anatel.gov.br/dadosabertos/paineis_de_dados/acessos/acessos_banda_larga_fixa.zip,
1.07 GB, dated 2026-11-04, downloaded 2026-11-22). The file also holds 2013 to 2025, not
converted. Use that URL as the `source` and 2026-11-04 as the date.

- **The last months are incomplete for small providers**, who report late: 10,962
  providers reported June 2026, 10,054 reported September. A fall in a small provider's
  numbers near the end of the series is usually a missing report, not lost customers.
  Compare months both of which the provider reported.
- The figures are self-declared. 3,832 providers have 1,000 connections or more, 464
  have 10,000 or more.
- Every provider's `cnpj` is in the CNPJ register; main activities are mostly `6110803`
  and `6190601`. *Checked 2026-11-22.*
- Not kept from the raw file: speed bands, technology in detail, type of product.
