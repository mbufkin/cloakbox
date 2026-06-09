# DataBox

**Let any LLM analyze your sensitive data — without ever showing it a real identity.**

DataBox builds a sanitized, analysis-ready copy of your database in which people are
replaced by stable, join-preserving tokens. An LLM queries the copy (read-only) and
sees tokens like `SUB_2c17917e63b5` instead of names. A separate, isolated, human-only
tool can re-identify when a person genuinely needs to — and every reversal is audited.

> Built on [DuckDB](https://duckdb.org/) + the [Model Context Protocol](https://modelcontextprotocol.io).
> Reuses mature building blocks; see [docs/04-prior-art.md](docs/04-prior-art.md).

```
 VAULT (real data)  ──build──►  DATA BOX (tokens, no PII)  ──read-only MCP──►  LLM
   read-only                          │
                                      └──►  MAPPING (isolated)  ◄── manual, human-only decoder
```

## Why it's different
Most "PII firewalls" redact text in flight as the AI hits real data — a detection
miss is a live leak. DataBox inverts that: it **pre-sanitizes the whole warehouse**
with an explicit, fail-closed policy, then lets the AI roam the clean copy freely.
And it **proves no analytical value was lost**: `equivalence_check.py` shows reports
return identical numbers on the vault and the box.

| | Runtime PII proxy | **DataBox** |
|---|---|---|
| Basis | Detection (miss = leak) | Explicit per-column policy + fail-closed scan |
| Cross-table joins | Best-effort | Preserved by deterministic tokens |
| Correctness | — | Equivalence proof in CI |
| Re-identification | Often inline/automatic | Isolated, manual, human-only, audited |

## Quickstart (synthetic data, ~1 minute)
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd pipeline
python3 make_example_vault.py     # generate a fake vault
python3 build_databox.py init     # create the secret salt (once)
python3 build_databox.py build    # vault -> sanitized databox + isolated mapping
python3 build_databox.py validate # fail-closed PII + k-anonymity scan
python3 equivalence_check.py      # prove the box == the vault, numerically
```
Full walkthrough: **[docs/quickstart.md](docs/quickstart.md)**.

## How it works
1. **Tokenize, deterministically.** `PREFIX_ + sha256(salt || domain || value)`.
   Same input → same token, so joins and distinct-counts survive; one-way, so the
   box can't be reversed. ([policy](docs/02-anonymization-policy.md))
2. **Fail closed.** `validate` scans for residual emails and malformed tokens and
   reports k-anonymity violations; a leak blocks the build.
3. **Gate read-only.** A DuckDB MCP server points only at `databox.duckdb`.
   ([gateway template](gateway/))
4. **Re-identify out-of-band.** The [decoder](decode/) is a manual, isolated,
   audited CLI — never reachable by the model.

## Layout
```
pipeline/   build engine, policy config, equivalence check, synthetic-data generator
decode/     isolated, human-only re-identification tool
gateway/    read-only MCP config + agent guardrail rule (templates)
docs/       architecture, anonymization policy, security, prior art, decoder, quickstart
```

## Point it at your own data
Edit [`pipeline/databox_config.py`](pipeline/databox_config.py): set the vault path
and adjust the column rules and report definitions to your schema. Re-run build +
equivalence. **Never commit real data or the salt** — see `.gitignore`.

## Security
Read [docs/03-security.md](docs/03-security.md). Key point: a read-only DuckDB
connection blocks writes but **does not** sandbox the filesystem — the real
isolation is OS file permissions keeping the vault, salt, and mapping out of the
gateway's reach (`pipeline/secure_paths.sh`). This is a pattern, not a compliance
certification; have counsel review regulated deployments.

## License
MIT — see [LICENSE](LICENSE).
