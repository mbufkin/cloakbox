# Quickstart

Run the entire pipeline on **synthetic data** in under a minute. No real data needed.

## 1. Install
```bash
cd cloakbox
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Generate a synthetic vault
```bash
cd pipeline
python3 make_example_vault.py        # writes data/vault.duckdb (all fake)
```

## 3. Build the sanitized Cloakbox
```bash
python3 build_cloakbox.py init        # one-time: creates the salt in ~/.cloakbox_vault/
python3 build_cloakbox.py build       # vault.duckdb -> cloakbox.duckdb + mapping.duckdb
python3 build_cloakbox.py validate    # fail-closed PII + k-anonymity scan
```

## 4. Prove nothing was lost
```bash
python3 equivalence_check.py         # reports must be IDENTICAL on vault vs box
```

## 5. (Optional) Wire up the read-only gateway
Copy `gateway/mcp.json.example` to your MCP client config (e.g. `.cursor/mcp.json`),
edit the absolute path to `data/cloakbox.duckdb`, and copy
`gateway/cloakbox-guardrails.example.mdc` into `.cursor/rules/`. The LLM now sees
tokens only.

## 6. (Human-only) Re-identify when truly needed
```bash
cd ../decode
python3 decode.py --text "Follow up with SUB_xxxxxxxxxxxx"
```

## Point it at your own data
Edit [`pipeline/cloakbox_config.py`](../pipeline/cloakbox_config.py):
set `CLOAKBOX_VAULT_PATH` (or the env var) to your warehouse, then adjust
`COLUMN_RULES` / `EXPLICIT_OVERRIDES` and the `AGG_REPORTS` / `RELABEL_REPORTS`
to match your schema. Re-run steps 3–4.
