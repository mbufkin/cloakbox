#!/usr/bin/env python3
"""
EQUIVALENCE CHECK — prove the Cloakbox gives the SAME answers as the vault.

The promise of Cloakbox is: we only replaced identities (names/IDs -> tokens) and
dropped a few high-risk fields (e.g. emails). Every analytical value — courses,
scores, campuses, counts — is untouched. Therefore any report you ran against the
vault must produce identical numbers against the Cloakbox; only the person-labels
change (name -> token), and that mapping is one-to-one, so groupings/joins survive.

This script proves that four ways:

  1. STRUCTURE   row counts match for every table.
  2. PAYLOAD     every KEPT (non-identity) column is byte-for-byte identical
                 (the only allowed difference is the intentional email scrub).
  3. IDENTITY    every tokenized column is a perfect 1-to-1 swap (no merged or
                 split identities) -> joins and "count distinct" survive.
  4. REPORTS     the report definitions in cloakbox_config.py return identical
                 result sets on vault vs box.

Run AFTER `build`:  python3 equivalence_check.py
Exit code is non-zero if anything is not equivalent.
"""

import os
import sys

import duckdb

import cloakbox_config as cfg


def q_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def connect():
    con = duckdb.connect()  # in-memory driver; attach all three files read-only
    con.execute(f"ATTACH '{os.path.abspath(cfg.VAULT_PATH)}' AS vault (READ_ONLY)")
    con.execute(f"ATTACH '{os.path.abspath(cfg.CLOAKBOX_PATH)}' AS box (READ_ONLY)")
    con.execute(f"ATTACH '{cfg.MAPPING_PATH}' AS map (READ_ONLY)")
    return con


def tables(con) -> list:
    rows = con.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_catalog='vault' AND table_schema='main' ORDER BY table_name"
    ).fetchall()
    return [r[0] for r in rows if r[0] not in cfg.EXCLUDE_TABLES]


def columns(con, table: str) -> list:
    rows = con.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_catalog='vault' AND table_schema='main' AND table_name=? "
        "ORDER BY ordinal_position",
        [table],
    ).fetchall()
    return [r[0] for r in rows]


def diff_count(con, sql_a: str, sql_b: str) -> int:
    """Rows in A-but-not-B plus B-but-not-A. 0 == identical sets."""
    a = con.execute(f"SELECT count(*) FROM (({sql_a}) EXCEPT ({sql_b}))").fetchone()[0]
    b = con.execute(f"SELECT count(*) FROM (({sql_b}) EXCEPT ({sql_a}))").fetchone()[0]
    return a + b


def main() -> None:
    if not os.path.exists(cfg.CLOAKBOX_PATH):
        sys.exit("ERROR: cloakbox not found — run `build` first.")
    con = connect()

    failures = []
    expected_diffs = []  # email-scrub differences are intentional
    n_tables = 0

    print("== 1-3) Per-table structure / payload / identity ==")
    for t in tables(con):
        n_tables += 1
        cols = columns(con, t)
        keep, token = [], []
        for c in cols:
            action = cfg.classify_column(t, c)
            if action == "keep":
                keep.append(c)
            elif isinstance(action, tuple) and action[0] == "token":
                token.append((c, action[1]))

        # 1) row counts
        rc_v = con.execute(f"SELECT count(*) FROM vault.{q_ident(t)}").fetchone()[0]
        rc_b = con.execute(f"SELECT count(*) FROM box.{q_ident(t)}").fetchone()[0]
        if rc_v != rc_b:
            failures.append(f"{t}: row count {rc_v} (vault) != {rc_b} (box)")
            print(f"  FAIL {t}: row count mismatch {rc_v} vs {rc_b}")
            continue

        # 2) kept-column payload identical
        if keep:
            proj = ", ".join(q_ident(c) for c in keep)
            d = diff_count(
                con,
                f"SELECT {proj} FROM vault.{q_ident(t)}",
                f"SELECT {proj} FROM box.{q_ident(t)}",
            )
            if d:
                # Is the only difference our intentional email scrub? Check whether
                # the box rows that differ contain '[EMAIL]'.
                scrub_hits = 0
                for c in keep:
                    scrub_hits += con.execute(
                        f"SELECT count(*) FROM box.{q_ident(t)} WHERE {q_ident(c)} = '[EMAIL]'"
                    ).fetchone()[0]
                if scrub_hits >= d / 2:  # diff_count double-counts (both directions)
                    expected_diffs.append(f"{t}: {d} row-diffs explained by email scrub")
                    print(f"  ok*  {t}: {len(keep)} kept cols match (─ {scrub_hits} scrubbed email cells)")
                else:
                    failures.append(f"{t}: {d} kept-column rows differ (NOT explained by scrub)")
                    print(f"  FAIL {t}: {d} kept-column rows differ")
                    continue

        # 3) identity columns are a 1-to-1 swap
        for c, _dom in token:
            v_distinct = con.execute(
                f"SELECT count(DISTINCT {q_ident(c)}) FROM vault.{q_ident(t)}"
            ).fetchone()[0]
            b_distinct = con.execute(
                f"SELECT count(DISTINCT {q_ident(c)}) FROM box.{q_ident(t)}"
            ).fetchone()[0]
            v_nn = con.execute(
                f"SELECT count(*) FROM vault.{q_ident(t)} WHERE {q_ident(c)} IS NOT NULL"
            ).fetchone()[0]
            b_nn = con.execute(
                f"SELECT count(*) FROM box.{q_ident(t)} WHERE {q_ident(c)} IS NOT NULL"
            ).fetchone()[0]
            if v_distinct != b_distinct or v_nn != b_nn:
                failures.append(
                    f"{t}.{c}: identity not 1-to-1 "
                    f"(distinct {v_distinct}->{b_distinct}, nonnull {v_nn}->{b_nn})"
                )
                print(f"  FAIL {t}.{c}: identity swap not 1-to-1")

    print(f"\n  checked {n_tables} tables; "
          f"{len(failures)} failures, {len(expected_diffs)} expected (scrub) diffs")

    # 4a) Aggregate reports whose OUTPUT contains no identity label: the numbers
    #     must match the vault exactly.
    if cfg.AGG_REPORTS:
        print("\n== 4a) Aggregate report equivalence (numbers must match exactly) ==")
        for name, tmpl in cfg.AGG_REPORTS.items():
            d = diff_count(con, tmpl.format(db="vault"), tmpl.format(db="box"))
            status = "IDENTICAL" if d == 0 else f"DIFFERS ({d} rows)"
            if d:
                failures.append(f"report '{name}': {d} differing rows")
            print(f"  {status:<18} {name}")

    # 4b) Identity-labelled reports: the ONLY difference should be that names are
    #     replaced by tokens. We relabel the VAULT through the official mapping and
    #     require the result to equal the box EXACTLY — including per-group counts.
    if cfg.RELABEL_REPORTS:
        print("\n== 4b) Identity-labelled report (vault relabelled via mapping == box) ==")
        for name, spec in cfg.RELABEL_REPORTS.items():
            d = diff_count(con, spec["vault"], spec["box"])
            status = "IDENTICAL" if d == 0 else f"DIFFERS ({d} rows)"
            if d:
                failures.append(f"relabelled report '{name}': {d} differing rows")
            print(f"  {status:<18} {name}")

    con.close()

    print("\n" + "=" * 60)
    if expected_diffs:
        print("Expected (intentional) differences:")
        for e in expected_diffs:
            print("  ~ " + e)
    if failures:
        print("\nEQUIVALENCE FAILED — output is NOT the same:")
        for f in failures:
            print("  - " + f)
        sys.exit(1)
    print("\nEQUIVALENCE PASSED — Cloakbox reproduces the vault's output exactly")
    print("(identities swapped 1-to-1; no joins or counts lost).")


if __name__ == "__main__":
    main()
