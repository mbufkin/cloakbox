# Contributing

Thanks for your interest in improving Cloakbox! This is a small, focused project, so
the contribution bar is simple: keep it **safe by default** and **provably correct**.

## Ground rules
- **Never commit real data or secrets.** The synthetic vault is generated locally;
  `data/`, `*.duckdb`, and the salt are gitignored. Double-check `git status` before
  committing.
- **Fail closed.** Any new sanitization path must make an unsafe build *fail*, not
  silently pass. If you add a transformation, add a matching check to `validate`.
- **Prove equivalence.** If you change how data is transformed, the equivalence
  check must still pass — and ideally gains a report that exercises your change.

## Dev setup
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd pipeline
python3 make_example_vault.py
python3 build_cloakbox.py init
python3 build_cloakbox.py build
python3 build_cloakbox.py validate
python3 equivalence_check.py
```
The same sequence runs in CI (`.github/workflows/ci.yml`) on every PR.

## Good first contributions
- Additional column-rule patterns / token domains in `cloakbox_config.py`.
- A Presidio-based detector for free-text PII (currently only emails are scrubbed).
- k-anonymity *enforcement* options (suppress / generalize) beyond the current report.
- Adapters or docs for other read-only MCP DuckDB servers.

## Style
- Python, standard library + DuckDB only where possible (keep deps minimal).
- Comment the *why*, not the *what*. Explain trade-offs and constraints.

## Reporting a security concern
Please open an issue describing the leak path (without including any real data). If
it's sensitive, note that in the issue and we'll arrange a private channel.
