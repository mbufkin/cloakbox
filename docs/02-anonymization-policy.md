# 02 — Anonymization policy

All policy lives in [`pipeline/cloakbox_config.py`](../pipeline/cloakbox_config.py).
This doc explains the *why* behind it.

## Per-column decision
Each column resolves to one of three actions, first match wins:

1. **`EXPLICIT_OVERRIDES[(table, column)]`** — surgical control for the few cases
   the global rules get wrong.
2. **`COLUMN_RULES`** — ordered regex rules against the lower-cased column name.
   One rule set covers the many spellings of the same field across many tables.
3. **default `keep`** — fail-OPEN here is acceptable *only* because `validate`
   fails CLOSED as a backstop (see below).

Actions: `keep` (copy unchanged), `drop` (omit), `("token", DOMAIN)` (replace with
a deterministic token).

## Deterministic pseudonymization
A token is `PREFIX_` + the first 12 hex chars of:

```
sha256( secret_salt || domain || value )
```

- **Deterministic** → the same input always yields the same token, so referential
  integrity (joins, distinct counts) is preserved across every table.
- **One-way** → the box has no path back to the value. Only the separately-stored
  mapping can reverse it.
- **Salted** → the salt is 32 random bytes kept in a `0600` file outside the repo
  and injected only as a runtime macro. Without it, short IDs could be brute-forced.
- **Domain-separated** → mixing the domain name into the hash means a subject's ID
  token and NAME token are unrelated; neither can reconstruct the other.

> **Keep the salt stable forever.** Rotating it changes every token and breaks
> joins against any previously decoded output.

## Why drop emails (instead of tokenizing)?
Free-text emails are high-risk and rarely needed for analytics. Named email columns
are dropped by rule, and as a **fail-closed backstop** every kept text column is
scrubbed of email-shaped substrings (`regexp_replace -> [EMAIL]`) so a stray address
hiding in a "Notes" field can't leak.

## k-anonymity
Tokenizing names is not enough: a combination of "innocent" columns
(`grade + campus + program`) can still single someone out. The `validate` step
reports any quasi-identifier group that maps to fewer than `K` distinct subjects
(default `k=5`). Enforcement strategy (suppress, generalize, or gate to a local
LLM) is a policy choice you layer on top.

## Local vs. cloud LLMs
Tables with sensitive attributes (ethnicity, disability, health) can be marked
`RESTRICTED_TABLES`. Even tokenized, you may want those reachable only by a *local*
model. Cloakbox marks them; your gateway policy enforces the gating.
