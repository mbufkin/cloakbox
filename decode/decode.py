#!/usr/bin/env python3
"""
Cloakbox DECODER — the isolated re-identification tool.

It takes output produced by an LLM (text, a file, or a CSV) that contains Cloakbox
tokens like `SUB_2c17917e63b5` and replaces them with the real values, using the
private mapping at `~/.cloakbox_vault/mapping.duckdb`.

WHY THIS IS A SEPARATE TOOL (read ../docs/05-decoder.md)
--------------------------------------------------------
Re-identification power is deliberately kept OUT of the gateway an LLM can reach.
This script:
  * is run BY A HUMAN, manually — never wired into an automated agent flow,
  * reads the mapping READ-ONLY from a directory the gateway cannot touch,
  * needs no network and imports nothing from the pipeline,
so a prompt-injection or bug on the LLM side has no path to real identities.

SAFETY
------
* Decoded output contains real PII. By default it prints to your screen; only write
  it to disk somewhere private (never back into the repo / cloakbox / any LLM-readable
  path).
* Every run is logged to `~/.cloakbox_vault/decode_audit.log` (TOKENS ONLY — never the
  decoded values), giving you an audit trail of what was re-identified and when.

USAGE
-----
  echo "Reach out to TCH_ab12cd34ef56"     | python3 decode.py --stdin
  python3 decode.py --text "SUB_2c17917e63b5 needs docs"
  python3 decode.py --file report.txt                  # prints decoded text
  python3 decode.py --file roster.csv --out ~/private/roster.decoded.csv
  python3 decode.py --file report.txt --report         # SAFE: counts only, no values
"""

import argparse
import datetime as _dt
import getpass
import os
import platform
import re
import sys

import duckdb

# --- Path resolution (independent of the pipeline, by design) ----------------
DECODE_DIR = os.environ.get(
    "CLOAKBOX_DECODE_DIR", os.path.expanduser("~/.cloakbox_vault")
)
MAPPING_PATH = os.path.join(DECODE_DIR, "mapping.duckdb")
AUDIT_LOG = os.path.join(DECODE_DIR, "decode_audit.log")

# A Cloakbox token is a short uppercase domain prefix + "_" + 12 hex chars.
# We match generically (don't hard-code prefixes) and rely on the mapping lookup,
# so new token domains keep working without editing this file.
TOKEN_RX = re.compile(r"\b[A-Z]{2,5}_[0-9a-f]{12}\b")


def load_mapping(tokens: set) -> dict:
    """Look up only the tokens we actually found. Returns {token: original_value}."""
    if not os.path.exists(MAPPING_PATH):
        sys.exit(
            f"ERROR: mapping not found at {MAPPING_PATH}\n"
            "  Build it first with the pipeline: `python3 build_cloakbox.py build`."
        )
    if not tokens:
        return {}
    con = duckdb.connect(MAPPING_PATH, read_only=True)
    placeholders = ", ".join("?" for _ in tokens)
    rows = con.execute(
        f"SELECT token, original_value FROM token_map WHERE token IN ({placeholders})",
        list(tokens),
    ).fetchall()
    con.close()
    return {tok: val for tok, val in rows}


def audit(source: str, found: set, decoded: int, missed: set) -> None:
    """Append a TOKENS-ONLY record of this decode run. Never logs real values.

    Records WHO (OS user) and WHERE (host) ran the decode. With several trusted
    staff able to re-identify, this is the accountability trail: every reversal is
    attributable to a person and a machine, while the sensitive values stay out of
    the log entirely.
    """
    os.makedirs(DECODE_DIR, mode=0o700, exist_ok=True)
    stamp = _dt.datetime.now().isoformat(timespec="seconds")
    try:
        user = getpass.getuser()
    except Exception:
        user = "unknown"
    host = platform.node() or "unknown"
    line = (
        f"{stamp}\tuser={user}\thost={host}\tsource={source}"
        f"\tfound={len(found)}\tdecoded={decoded}\tmissed={len(missed)}"
    )
    if missed:
        line += "\tmissed_tokens=" + ",".join(sorted(missed))
    with open(AUDIT_LOG, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def decode_text(text: str):
    """Return (decoded_text, found_tokens, mapping, missed_tokens)."""
    found = set(TOKEN_RX.findall(text))
    mapping = load_mapping(found)
    missed = {t for t in found if t not in mapping}

    def _sub(m):
        tok = m.group(0)
        return mapping.get(tok, tok)  # leave unknown tokens untouched

    return TOKEN_RX.sub(_sub, text), found, mapping, missed


def main() -> None:
    ap = argparse.ArgumentParser(description="Cloakbox isolated decoder")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--text", help="decode a literal string")
    src.add_argument("--file", help="decode a text/CSV file")
    src.add_argument("--stdin", action="store_true", help="decode piped stdin")
    ap.add_argument("--out", help="write decoded output here (contains PII — keep private)")
    ap.add_argument(
        "--report",
        action="store_true",
        help="SAFE mode: print only how many tokens were found/decoded, no values",
    )
    args = ap.parse_args()

    if args.text is not None:
        text, source = args.text, "text"
    elif args.stdin:
        text, source = sys.stdin.read(), "stdin"
    else:
        with open(args.file, "r", encoding="utf-8") as fh:
            text = fh.read()
        source = os.path.basename(args.file)

    decoded_text, found, mapping, missed = decode_text(text)
    audit(source, found, len(mapping), missed)

    # --report is shareable: it reveals counts only, never the real values.
    if args.report:
        by_domain = {}
        for tok in found:
            dom = tok.split("_", 1)[0]
            by_domain[dom] = by_domain.get(dom, 0) + 1
        print(f"tokens found : {len(found)}")
        print(f"decoded      : {len(mapping)}")
        print(f"not in map   : {len(missed)}")
        print("by prefix    : " + (", ".join(f"{k}={v}" for k, v in sorted(by_domain.items())) or "—"))
        return

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(decoded_text)
        print(f"Wrote decoded output to {args.out}", file=sys.stderr)
        print(
            f"  WARNING: this file contains REAL PII "
            f"({len(mapping)} tokens decoded, {len(missed)} unknown). Keep it private.",
            file=sys.stderr,
        )
    else:
        sys.stdout.write(decoded_text)
        if not decoded_text.endswith("\n"):
            sys.stdout.write("\n")
        if missed:
            print(
                f"[decoder] {len(missed)} token(s) had no mapping and were left as-is.",
                file=sys.stderr,
            )


if __name__ == "__main__":
    main()
