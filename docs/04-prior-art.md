# 04 — Prior art & how Cloakbox differs

There is a healthy ecosystem of "PII firewalls" for LLMs. Cloakbox deliberately
reuses their mature building blocks and only adds the thin glue that's specific to
the **pre-sanitized analytical warehouse** pattern.

## The landscape (mostly runtime text proxies)
Most tools sit in the **message path** and redact PII from whatever text flows by
(regex/NER/Presidio), then rehydrate on the way back:

| Project | Shape |
|---|---|
| [mcp-zero](https://github.com/abwaters/mcp-zero) | MCP gateway: identity + policy + inline Presidio masking + audit |
| [CloakLLM](https://github.com/cloakllm/CloakLLM) | PII cloaking + tamper-evident audit logs; has an MCP server |
| [gate](https://github.com/GaaraZhu/gate) | Deterministic redaction of query results before the model |
| [pii-firewall](https://github.com/neretj/llm-pii-firewall) | Detect → anonymize → rehydrate around the LLM call |
| [armos](https://github.com/armos-ai/armos-python) / [llm-hasher](https://github.com/yemrealtanay/llm-hasher) | Reversible token-vault middleware for SDK calls |

These are excellent for **unstructured** chat/RAG traffic.

## How Cloakbox differs
Runtime proxies *let the AI hit real data and scrub on the fly* — a detection miss
is a live leak. Cloakbox inverts that: it **pre-builds a separate, materialized,
sanitized analytical copy** with an explicit allow-list, then lets the AI roam the
clean copy freely.

| | Runtime PII proxy | Cloakbox |
|---|---|---|
| When | At query time, on bytes in flight | Ahead of time, on the whole warehouse |
| Basis | Detection (miss = leak) | Explicit per-column policy + fail-closed scan |
| Joins across tables | Best-effort | Preserved by design (deterministic tokens) |
| Correctness proof | — | `equivalence_check.py` proves identical report output |
| Re-identification | Often inline/automatic | Isolated, manual, human-only, audited |

## Components we reuse rather than reinvent
- **Gateway:** an existing read-only DuckDB MCP server (e.g.
  `mcp-server-motherduck`). Zero code.
- **Tokenization:** the proven HMAC/hash pattern, done in DuckDB SQL.
- **PII detection (optional):** Microsoft Presidio to catch new PII columns on
  schema drift.
- **k-anonymity / risk:** [ARX](https://arx.deidentifier.org/) for periodic risk
  audits; a simple `GROUP BY ... HAVING` for the in-pipeline report.

**Bottom line:** every hard part has a mature building block, but no single project
does "DuckDB → sanitized DuckDB → read-only LLM gateway + isolated decoder + an
equivalence proof" end-to-end. That's the niche this repo fills.
