#!/usr/bin/env python3
"""CLI for the SQL boatman (propose and/or execute without Streamlit).

  python scripts/boatman_cli.py "IBC passers by school" --propose
  python scripts/boatman_cli.py --sql "SELECT * FROM dim_campus" --run
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pipeline"))

from boatman_sql import execute_readonly, propose_sql, proposal_to_dict  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Cloakbox SQL boatman CLI")
    parser.add_argument("question", nargs="?", help="Natural-language question")
    parser.add_argument("--propose", action="store_true", help="LLM propose only")
    parser.add_argument("--run", action="store_true", help="Execute --sql or proposed SQL")
    parser.add_argument("--sql", help="SQL to validate/execute (skips LLM)")
    parser.add_argument("--include-raw", action="store_true")
    args = parser.parse_args()

    sql = args.sql
    if args.question and not sql:
        proposal = propose_sql(args.question, include_raw=args.include_raw)
        print(json.dumps(proposal_to_dict(proposal), indent=2))
        if proposal.error:
            return 1
        sql = proposal.sql
        if args.propose and not args.run:
            return 0

    if args.run or (sql and not args.propose):
        if not sql:
            print("No SQL to run", file=sys.stderr)
            return 2
        result = execute_readonly(sql)
        print(json.dumps(result.status_for_llm(), indent=2))
        if result.ok and result.dataframe is not None:
            # Print a small preview to stdout for humans; not for LLM pipes
            print("\n--- preview (human) ---")
            print(result.dataframe.head(20).to_string(index=False))
        return 0 if result.ok else 1

    print("Pass a question and/or --sql, with --propose and/or --run", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
