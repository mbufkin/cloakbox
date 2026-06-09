# Cloakbox decoder (isolated re-identification)

This is the **only** tool that can turn Cloakbox tokens back into real values, and
it is deliberately kept away from anything an LLM can reach.

## Isolation rules
- Run it **manually**, as a human. Never wire it into an agent or automated flow.
- It reads `~/.cloakbox_vault/mapping.duckdb` **read-only** and imports nothing
  from the pipeline — no network, no shared state.
- Decoded output contains **real PII**. Keep it out of the repo, the cloakbox, and
  any LLM-readable path.

## Usage
```bash
# Decode tokens in a string / file / stdin (prints to screen by default)
python3 decode.py --text "Contact SUB_2c17917e63b5"
python3 decode.py --file report.txt
echo "TCH_ab12cd34ef56" | python3 decode.py --stdin

# Write decoded output to a PRIVATE location
python3 decode.py --file roster.csv --out ~/private/roster.decoded.csv

# SAFE mode — counts only, no real values (safe to share/screenshot)
python3 decode.py --file report.txt --report
```

## Audit trail
Every run appends a **tokens-only** line (timestamp, user, host, counts) to
`~/.cloakbox_vault/decode_audit.log`. Real values are never logged — the log proves
*who re-identified what and when* without itself becoming a leak.
