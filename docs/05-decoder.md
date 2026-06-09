# 05 — The isolated decoder

Re-identification is the most dangerous capability in the system, so it is the most
isolated. See [`decode/`](../decode/) for the tool and its README.

## Design principles
- **Physically separate.** The decoder imports nothing from the pipeline and reads
  only `~/.cloakbox_vault/mapping.duckdb` (read-only). It has no network.
- **Human-triggered only.** It is a CLI a person runs. It is never registered as an
  MCP tool and never wired into an agent loop. An LLM literally has no handle to it.
- **Out of reach of the gateway.** The mapping and salt live outside the repo, in a
  directory the gateway's OS user cannot read.
- **Audited, without leaking.** Every run logs *who/where/when/how-many* to a
  tokens-only audit log. Real values never enter the log.

## Why not just let the model re-identify when needed?
Because then re-identification is one prompt-injection away. Keeping the reverse
map behind a manual, human-only boundary means the worst-case outcome of an AI-side
compromise is "the model saw tokens" — not "the model dumped the student roster."

## Typical flow
1. Analyst asks the AI (via the read-only gateway) for a result. The answer comes
   back referencing tokens (`SUB_…`, `TCH_…`).
2. If a human genuinely needs the real names, that person runs `decode.py` on the
   AI's output, on a trusted machine, writing to a private location.
3. The audit log records that a re-identification happened.
