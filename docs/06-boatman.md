# 06 — SQL Boatman (research-backed)

Natural-language → DuckDB SQL for `data/cloakbox.duckdb`, with a hard dual-output
boundary: the **model proposes SQL**; a **separate UI pane** shows result rows;
**query result cell values never re-enter the model context**.

## Why this design

| Source | Finding | What we do |
|---|---|---|
| [Vanna 2.0 dual-output](https://vanna.ai/docs/why-we-built-this) | LLM sees row counts; user sees the table | Results pane only; chat gets status/schema |
| [DIN-SQL](https://arxiv.org/abs/2304.11015) | Schema linking + cell-value ID before SQL | Rich schema cards + safe campus/org value hints |
| [DAIL-SQL](https://arxiv.org/abs/2308.15363) | Few-shot schema-as-SQL works well | Curated NL→JSON examples |
| [LinkAlign](https://arxiv.org/abs/2503.18596) | Retrieval quality dominates generation | Synonym expansion + intent boosts |
| [LitE-SQL / CHESS](https://arxiv.org/html/2510.09014) | Ground NL entities to real DB values | `lookup_value_hints` on campus/department only |
| [OWASP LLM Top 10 2025](https://owasp.org/www-project-top-10-for-large-language-model-applications/) | Insecure output handling + excessive agency | sqlglot SELECT-only gate; human approve before run; `read_only` DuckDB |

## Helping the model (without leaking people)

1. **Rich cards** — `grain`, `use_when`, `avoid_when`, `synonyms`
2. **Intent retrieval** — boost likely tables from the question
3. **Safe value hints** — DISTINCT campus/department/subject matches only (never names)
4. **Prompt rules** — unique headcounts → `COUNT(DISTINCT …)`; campus → `ILIKE`

## Boundary

- Opens **only** `data/cloakbox.duckdb` with `read_only=True`
- Never opens the vault, mapping, or salt
- Tokens (`SUB_…`, `SNM_…`, `EMP_…`, `TCH_…`) stay opaque
- Audit log stores SQL + status — **not** result dumps

## Run

```bash
cd pipeline
python3 make_example_vault.py
python3 build_cloakbox.py init   # once
python3 build_cloakbox.py build
cd ..
python3 scripts/generate_schema_cards.py
python3 scripts/run_boatman_eval.py
python3 -m streamlit run app/boatman.py
```
