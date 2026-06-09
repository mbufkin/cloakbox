# 03 — Security & isolation

Cloakbox's safety comes from **layered controls**, not a single trick. No one control
is trusted on its own.

## Controls
| Control | What it stops |
|---|---|
| Vault opened `READ_ONLY` | The pipeline can never write to / corrupt source data |
| Salt in a `0600` file, outside the repo | Tokens can't be brute-forced; salt never committed |
| Salt injected as a runtime TEMP MACRO | Secret never lands in `cloakbox.duckdb` or generated SQL |
| Mapping stored outside the repo (`~/.cloakbox_vault/`) | The gateway process can't reach re-identification data |
| Read-only MCP gateway pointed only at `cloakbox.duckdb` | The LLM can't write, and can't open other files |
| `.cursorignore` + Cursor rule | The editor's own agent won't read the vault/mapping/salt |
| Fail-closed `validate` (email scan + token format) | A leak blocks the build (non-zero exit) instead of shipping |
| Tokens-only decode audit log | Every re-identification is attributable, without logging PII |

## The critical caveat (read this)
A DuckDB read-only connection **stops writes but does not sandbox the
filesystem**. Read-only is *necessary, not sufficient*. The gateway must:
- point **only** at `cloakbox.duckdb`, and
- run as a user/process that has **no read access** to the vault, mapping, or salt.

That OS-level separation (file permissions / separate directory) is what actually
contains the secret — see `pipeline/secure_paths.sh`.

## Honest limitations
- **k-anonymity is reported, not enforced** by default. You decide how to act on it.
- **Free-text leakage** beyond emails (a name typed into a notes field) is not
  fully caught by regex. Consider Presidio-style detection on free-text columns
  (see [prior art](04-prior-art.md)).
- **Determinism enables frequency analysis.** Tokens are stable, so an attacker who
  already knows the data distribution could infer some mappings. Acceptable for an
  internal, trusted-analyst setting; not a substitute for true differential privacy.
- This is a **framework/pattern**, not a compliance certification. If you operate
  under FERPA/HIPAA/GDPR, have counsel review your specific deployment.
