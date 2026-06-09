#!/usr/bin/env python3
"""
Cloakbox build engine — turns a read-only vault into a sanitized cloakbox.duckdb
plus an isolated mapping.duckdb used for manual re-identification.

Subcommands
-----------
  init      Create the decode directory + generate a secret salt (run once).
  build     Read the vault (read-only) and (re)build cloakbox.duckdb + mapping.duckdb.
  validate  Scan the cloakbox for leaked PII and report k-anonymity violations.

Best-practice notes (why it is built this way)
----------------------------------------------
* The vault is opened with READ_ONLY so a bug here can NEVER corrupt source data.
* The secret salt lives in a 0600 file outside the repo and is mixed into every
  hash; it is injected only as a TEMP MACRO, so it is never written into
  cloakbox.duckdb nor into the audited, human-readable generated SQL.
* Tokens are deterministic (same input -> same token) so joins survive, but they
  are one-way: cloakbox.duckdb has no path back to real identities. Only
  mapping.duckdb (kept on the isolated decode side) can reverse them.
* Validation FAILS CLOSED: if any email-shaped value or mis-formatted token is
  found, the build is treated as unsafe (non-zero exit).
"""

import argparse
import os
import secrets
import sys

import duckdb

import cloakbox_config as cfg


# ---------------------------------------------------------------------------
# Salt handling
# ---------------------------------------------------------------------------
def load_salt() -> str:
    """Load the secret salt from $CLOAKBOX_SALT or the 0600 salt file.

    We refuse to run without a salt rather than silently using a weak default:
    an empty/known salt would let an attacker brute-force short, guessable
    identifiers back out of the tokens.
    """
    salt = os.environ.get("CLOAKBOX_SALT")
    if salt:
        return salt
    if os.path.exists(cfg.SALT_FILE):
        with open(cfg.SALT_FILE, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    sys.exit(
        "ERROR: no salt found.\n"
        f"  Run `python build_cloakbox.py init` to generate one at {cfg.SALT_FILE},\n"
        "  or set the CLOAKBOX_SALT environment variable."
    )


def cmd_init(_args) -> None:
    """Create the restricted decode directory and a strong random salt."""
    os.makedirs(cfg.DECODE_DIR, mode=0o700, exist_ok=True)
    os.chmod(cfg.DECODE_DIR, 0o700)
    if os.path.exists(cfg.SALT_FILE):
        print(f"Salt already exists at {cfg.SALT_FILE} — leaving it untouched.")
        return
    # 32 bytes of entropy, hex-encoded. Keep this STABLE forever: rotating it
    # changes every token and breaks joins against previously decoded output.
    salt = secrets.token_hex(32)
    with open(cfg.SALT_FILE, "w", encoding="utf-8") as fh:
        fh.write(salt + "\n")
    os.chmod(cfg.SALT_FILE, 0o600)
    print(f"Wrote a new secret salt to {cfg.SALT_FILE} (mode 600).")
    print("Back this file up securely. If you lose it you can rebuild the cloakbox,")
    print("but tokens will change and old decoded references will no longer match.")


# ---------------------------------------------------------------------------
# SQL helpers
# ---------------------------------------------------------------------------
def q_ident(name: str) -> str:
    """Safely double-quote a SQL identifier (handles spaces, '#', digits, etc.)."""
    return '"' + name.replace('"', '""') + '"'


def q_lit(text: str) -> str:
    """Safely single-quote a SQL string literal."""
    return "'" + text.replace("'", "''") + "'"


def token_expr(col: str, domain: str) -> str:
    """SQL turning a column value into a prefixed deterministic token.

    Uses the tok() TEMP MACRO (which carries the secret salt) so the salt never
    appears in this expression or in the emitted SQL file.
    """
    prefix = cfg.DOMAIN_PREFIX[domain]
    return (
        f"CASE WHEN {q_ident(col)} IS NULL THEN NULL "
        f"ELSE {q_lit(prefix + '_')} || tok(CAST({q_ident(col)} AS VARCHAR), {q_lit(domain)}) "
        f"END AS {q_ident(col)}"
    )


def list_tables(con, catalog: str) -> list:
    # information_schema spans EVERY attached database, so we filter by
    # table_catalog or we would pick up tables from the vault/map attachments.
    rows = con.execute(
        """
        SELECT table_name
        FROM information_schema.tables
        WHERE table_catalog = ? AND table_schema = 'main'
        ORDER BY table_name
        """,
        [catalog],
    ).fetchall()
    return [r[0] for r in rows]


def list_columns(con, table: str, catalog: str) -> list:
    rows = con.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_catalog = ? AND table_schema = 'main' AND table_name = ?
        ORDER BY ordinal_position
        """,
        [catalog, table],
    ).fetchall()
    return [r[0] for r in rows]


def list_columns_typed(con, table: str, catalog: str) -> list:
    rows = con.execute(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_catalog = ? AND table_schema = 'main' AND table_name = ?
        ORDER BY ordinal_position
        """,
        [catalog, table],
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def keep_expr(col: str, data_type: str) -> str:
    """Emit a kept column. For text columns we scrub stray emails as a safety net.

    Column rules catch *named* PII columns, but a free-text/notes column can still
    hide an email in a single row (e.g. a 'Notes' or mislabeled 'Org' field).
    Scrubbing here is the backstop that keeps the build fail-closed.
    """
    if (data_type or "").upper().startswith("VARCHAR"):
        return (
            f"regexp_replace({q_ident(col)}, {q_lit(EMAIL_RX)}, '[EMAIL]', 'g') "
            f"AS {q_ident(col)}"
        )
    return q_ident(col)


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------
def cmd_build(_args) -> None:
    salt = load_salt()

    cloakbox_path = os.path.abspath(cfg.CLOAKBOX_PATH)
    os.makedirs(os.path.dirname(cloakbox_path), exist_ok=True)
    os.makedirs(cfg.DECODE_DIR, mode=0o700, exist_ok=True)

    # Start from clean output files so a rebuild always mirrors the current vault.
    for p in (cloakbox_path, cfg.MAPPING_PATH):
        if os.path.exists(p):
            os.remove(p)

    # cloakbox is the primary (writable) connection; vault is attached read-only.
    con = duckdb.connect(cloakbox_path)
    con.execute(f"ATTACH {q_lit(os.path.abspath(cfg.VAULT_PATH))} AS vault (READ_ONLY)")
    con.execute(f"ATTACH {q_lit(cfg.MAPPING_PATH)} AS map")

    # The salt-bearing macro. TEMP => lives only in this connection, never on disk.
    con.execute(
        f"CREATE TEMP MACRO tok(v, d) AS "
        f"substr(sha256({q_lit(salt)} || d || CAST(v AS VARCHAR)), 1, {cfg.TOKEN_HEX_LEN})"
    )

    con.execute(
        "CREATE TABLE map.token_map ("
        "  domain VARCHAR, token VARCHAR, original_value VARCHAR"
        ")"
    )

    # Track, per domain, the (table, column) source columns so we can build the
    # reverse mapping afterwards.
    domain_sources = {d: [] for d in cfg.DOMAIN_PREFIX}
    tokenized_cols = {}  # table -> [(column, domain)]
    generated_sql = []   # human-auditable SQL (salt-free)

    tables = [t for t in list_tables(con, "vault") if t not in cfg.EXCLUDE_TABLES]
    print(f"Building cloakbox from {len(tables)} tables (excluded: {sorted(cfg.EXCLUDE_TABLES)})\n")

    for table in tables:
        cols = list_columns_typed(con, table, "vault")
        select_parts = []
        col_actions = []
        for col, dtype in cols:
            action = cfg.classify_column(table, col)
            if action == "drop":
                col_actions.append((col, "drop"))
                continue
            if isinstance(action, tuple) and action[0] == "token":
                domain = action[1]
                select_parts.append(token_expr(col, domain))
                domain_sources[domain].append((table, col))
                tokenized_cols.setdefault(table, []).append((col, domain))
                col_actions.append((col, f"token:{domain}"))
            else:  # keep (text columns get the email-scrub backstop)
                select_parts.append(keep_expr(col, dtype))
                col_actions.append((col, "keep"))

        select_sql = ",\n  ".join(select_parts)
        ddl = (
            f"CREATE TABLE {q_ident(table)} AS\nSELECT\n  {select_sql}\n"
            f"FROM vault.{q_ident(table)};"
        )
        con.execute(ddl)
        generated_sql.append(ddl)

        n_tok = sum(1 for _, a in col_actions if a.startswith("token"))
        n_drop = sum(1 for _, a in col_actions if a == "drop")
        flag = "  [RESTRICTED]" if table in cfg.RESTRICTED_TABLES else ""
        print(f"  {table:<40} keep={len(cols)-n_tok-n_drop} token={n_tok} drop={n_drop}{flag}")

    # ----- Build the reverse mapping (decode side) -----
    print("\nBuilding decode mapping (mapping.duckdb) ...")
    for domain, sources in domain_sources.items():
        if not sources:
            continue
        prefix = cfg.DOMAIN_PREFIX[domain]
        union = "\nUNION\n".join(
            f"SELECT DISTINCT CAST({q_ident(c)} AS VARCHAR) AS v "
            f"FROM vault.{q_ident(t)} WHERE {q_ident(c)} IS NOT NULL"
            for t, c in sources
        )
        con.execute(
            f"INSERT INTO map.token_map "
            f"SELECT DISTINCT {q_lit(domain)} AS domain, "
            f"{q_lit(prefix + '_')} || tok(v, {q_lit(domain)}) AS token, v AS original_value "
            f"FROM ({union})"
        )
        n = con.execute(
            "SELECT count(*) FROM map.token_map WHERE domain = ?", [domain]
        ).fetchone()[0]
        print(f"  {domain:<14} {n} distinct values mapped")

    con.close()

    # ----- Emit the audited, salt-free SQL -----
    build_dir = os.path.join(os.path.dirname(__file__), "build")
    os.makedirs(build_dir, exist_ok=True)
    sql_path = os.path.join(build_dir, "generated_sync.sql")
    with open(sql_path, "w", encoding="utf-8") as fh:
        fh.write(
            "-- AUTO-GENERATED by build_cloakbox.py. Do not edit.\n"
            "-- The tok() macro (which carries the secret salt) is created at runtime\n"
            "-- and is intentionally NOT included here, so this file holds no secret.\n\n"
        )
        fh.write("\n\n".join(generated_sql) + "\n")

    print(f"\nDone.\n  cloakbox: {cloakbox_path}\n  mapping: {cfg.MAPPING_PATH}\n  sql:     {sql_path}")
    print("\nNext: `python build_cloakbox.py validate`")


# ---------------------------------------------------------------------------
# validate
# ---------------------------------------------------------------------------
EMAIL_RX = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"


def cmd_validate(_args) -> None:
    cloakbox_path = os.path.abspath(cfg.CLOAKBOX_PATH)
    if not os.path.exists(cloakbox_path):
        sys.exit("ERROR: cloakbox not found. Run `build` first.")

    con = duckdb.connect(cloakbox_path, read_only=True)
    failures = []

    catalog = con.execute("SELECT current_database()").fetchone()[0]
    tables = list_tables(con, catalog)

    # 1) Residual email scan across every VARCHAR column. Fails closed.
    print("== Residual PII scan (emails) ==")
    for table in tables:
        cols = con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_catalog=? AND table_schema='main' AND table_name=? AND data_type='VARCHAR'",
            [catalog, table],
        ).fetchall()
        for (col,) in cols:
            hits = con.execute(
                f"SELECT count(*) FROM {q_ident(table)} "
                f"WHERE {q_ident(col)} IS NOT NULL "
                f"AND regexp_matches({q_ident(col)}, {q_lit(EMAIL_RX)})"
            ).fetchone()[0]
            if hits:
                failures.append(f"EMAIL leak: {table}.{col} ({hits} rows)")
                print(f"  FAIL {table}.{col}: {hits} email-shaped values")
    if not failures:
        print("  OK — no email-shaped values found.")

    # 2) Token format check: tokenized columns must look like PREFIX_<hex>.
    print("\n== Token format check ==")
    prefixes = "|".join(cfg.DOMAIN_PREFIX.values())
    token_rx = f"^({prefixes})_[0-9a-f]{{{cfg.TOKEN_HEX_LEN}}}$"
    for table in tables:
        for col in list_columns(con, table, catalog):
            action = cfg.classify_column(table, col)
            if isinstance(action, tuple) and action[0] == "token":
                bad = con.execute(
                    f"SELECT count(*) FROM {q_ident(table)} "
                    f"WHERE {q_ident(col)} IS NOT NULL "
                    f"AND NOT regexp_matches({q_ident(col)}, {q_lit(token_rx)})"
                ).fetchone()[0]
                if bad:
                    failures.append(f"BAD TOKEN: {table}.{col} ({bad} rows)")
                    print(f"  FAIL {table}.{col}: {bad} values not in token format")
    print("  (checked all policy-tokenized columns)")

    # 3) k-anonymity report on tables that carry a subject token + quasi-identifiers.
    print(f"\n== k-anonymity report (k={cfg.K_ANONYMITY}) ==")
    any_qi = False
    for table in tables:
        cols = list_columns(con, table, catalog)
        subj_cols = [
            c for c in cols
            if isinstance(cfg.classify_column(table, c), tuple)
            and cfg.classify_column(table, c)[1] == "subject_id"
        ]
        qi_cols = [c for c in cols if cfg.is_qi(c)]
        if not subj_cols or not qi_cols:
            continue
        any_qi = True
        subj = subj_cols[0]
        group_keys = ", ".join(q_ident(c) for c in qi_cols)
        viol = con.execute(
            f"SELECT count(*) FROM ("
            f"  SELECT {group_keys}, count(DISTINCT {q_ident(subj)}) AS n "
            f"  FROM {q_ident(table)} GROUP BY {group_keys} "
            f"  HAVING n < {cfg.K_ANONYMITY}"
            f")"
        ).fetchone()[0]
        tag = " [RESTRICTED]" if table in cfg.RESTRICTED_TABLES else ""
        marker = "WARN" if viol else "ok  "
        print(f"  {marker} {table}{tag}: {viol} QI-groups below k on ({', '.join(qi_cols)})")
    if not any_qi:
        print("  (no tables had both a subject token and quasi-identifier columns)")

    con.close()

    print("\n" + ("VALIDATION FAILED" if failures else "VALIDATION PASSED"))
    if failures:
        for f in failures:
            print("  - " + f)
        sys.exit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Cloakbox build engine")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create decode dir + secret salt").set_defaults(func=cmd_init)
    sub.add_parser("build", help="build cloakbox.duckdb + mapping.duckdb").set_defaults(func=cmd_build)
    sub.add_parser("validate", help="scan cloakbox for PII + k-anonymity").set_defaults(func=cmd_validate)
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
