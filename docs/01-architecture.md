# 01 — Architecture

Cloakbox has three layers. The whole design exists so that **an LLM can do real
analytical work on your data without ever seeing a real identity** — and so a bug
or prompt-injection on the AI side has no path back to the sensitive source.

```
┌─────────────────────┐     build_cloakbox.py      ┌──────────────────────┐
│  VAULT               │  ───────────────────────► │  CLOAKBOX            │
│  vault.duckdb        │   (read-only attach)       │  cloakbox.duckdb      │
│  real names + IDs    │                            │  tokens, no PII      │
└─────────────────────┘            │               └──────────────────────┘
                                   │                          ▲
                                   │ writes                   │ read-only MCP
                                   ▼                          │
                        ┌──────────────────────┐     ┌────────┴─────────┐
                        │  MAPPING (isolated)   │     │  LLM / Gateway   │
                        │  mapping.duckdb       │     │  sees tokens     │
                        │  token -> real value  │     │  only            │
                        └──────────────────────┘     └──────────────────┘
                                   ▲
                                   │ manual, human-only
                          ┌────────┴─────────┐
                          │  decode/decode.py │
                          └──────────────────┘
```

## Layer 1 — The Vault
Your real warehouse. Cloakbox opens it **READ-ONLY** and never writes to it, so the
pipeline can never corrupt or leak source data through a write path.

## Layer 2 — The Cloakbox
A separate, materialized `cloakbox.duckdb` that is a faithful analytical copy of the
vault with identities replaced by **deterministic tokens** and high-risk fields
(emails) dropped/scrubbed. Because tokenization is deterministic, joins and
"count distinct" still work — the data stays *useful*, just not *identifying*.

## Layer 3 — The Gateway
A **read-only** [DuckDB MCP server](04-prior-art.md) pointed only at
`cloakbox.duckdb`. The LLM queries through this and sees tokens only.

## The Mapping (isolated, off to the side)
`mapping.duckdb` holds `token -> real value`. It lives **outside the repo** in a
restricted directory the gateway process cannot reach. It is only ever read by the
manual `decode/decode.py` tool.

## Why DuckDB makes this simple
- **Embedded + file-based:** the vault, the box, and the mapping are just files,
  so "separation" is real filesystem/permission separation, not config you can
  fat-finger.
- **`ATTACH ... (READ_ONLY)`:** the build reads the vault and writes the box in one
  process with a hard read-only guarantee on the source.
- **`sha256()` in SQL:** deterministic tokenization happens in-engine; nothing is
  exported to another tool.
- **Mature read-only MCP servers exist** — the gateway is assembly, not code.
