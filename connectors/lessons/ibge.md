# IBGE: its API, and what to know before trusting a number

What is true of every table in `data/ibge/`, and how to get from IBGE what they do not
hold. Each table there is one of IBGE's aggregates (SIDRA tables), read through its API.
Use the aggregate's address, `https://servicodados.ibge.gov.br/api/v3/agregados/<number>`,
as the `source`, with the date its card says IBGE last changed it.

- **IBGE publishes aggregates, never a company**: every table here is keyed by
  municipality and year, none by CNPJ. `municipio_ibge` is IBGE's 7-digit code; it
  joins to `municipio_ibge` in `data/anatel/broadband-by-municipality/`, and its first
  six digits to `municipio_ibge6` in `data/ans/` and `data/cnes/`. The CNPJ register's
  `municipio` is Receita's own code, not IBGE's.
- Join on the code, never on the name: IBGE itself writes a municipality "Name - UF" in
  some aggregates and "Name (UF)" in others.
- IBGE writes `-` for zero, which the tables here hold as 0, and three signs for no
  figure, which they leave empty: `..` (does not apply), `...` (not available) and `X`
  (withheld so that no respondent can be identified). The API returns them as text.

## Getting what the tables do not hold

**IBGE's API needs no key and no client: one `curl` per request.** Two hosts serve the
same aggregates:

    https://servicodados.ibge.gov.br/api/v3/agregados/<table>/periodos/<period>/variaveis/<variable>?localidades=N6[<codes>]
    https://apisidra.ibge.gov.br/values/t/<table>/n<level>/<places>/v/<variable>/p/<period>

- **Use `curl -g`**: without it curl reads the brackets in `N6[all]` as a range and
  sends something else.
- **One request covers every municipality**: `N6[all]` on the first host, `n6/all` on
  the second. Several variables go in one request joined by `|` (`variaveis/37|543`),
  several years as `2019|2021` or `2019-2021`. Asking one municipality at a time is a
  run's worth of requests for one table.
- Levels: `N1` Brazil, `N2` the five regions, `N3` states, `N6` municipalities.
- What an aggregate holds, and its years:
  `https://servicodados.ibge.gov.br/api/v3/agregados/<table>/metadados` and
  `.../<table>/periodos`. The list of all aggregates, by survey:
  `https://servicodados.ibge.gov.br/api/v3/agregados`.
- **A request is capped at 100,000 values** (places × variables × years × categories).
  `apisidra.ibge.gov.br` says so when refusing one ("Quantidade de valores solicitados:
  122540 excedeu o limite: 100000", HTTP 400); `servicodados.ibge.gov.br` answers a
  bare HTTP 500 "Internal server error" instead. Split by year or by variable: for all
  5,570 municipalities, at most 17 variables × years in one request. *Both answers seen
  2026-12-06; IBGE's documentation pages answer 403 to an agent.*
- How many people carry a first name, by decade of birth, from the 2010 census:
  `https://servicodados.ibge.gov.br/api/v2/censos/nomes/<name>` (`?sexo=F` or `M`).
- Which releases exist on a subject: `https://servicodados.ibge.gov.br/api/v3/noticias/?busca=<words>&tipo=release`
  gives each one's title, date and survey. The release's own page answers 403.

**Which of IBGE's hosts answer an agent**: the two API hosts above, `ftp.ibge.gov.br`
(IBGE's file server) and the files the news agency attaches to a release
(`agenciadenoticias.ibge.gov.br/media/...`, which runs have cited). The pages of
`www.ibge.gov.br`, `biblioteca.ibge.gov.br` and `agenciadenoticias.ibge.gov.br` answer
403. *Seen 2026-12-06.*
