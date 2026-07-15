#!/usr/bin/env python3
"""Golden eval for Cloakbox SQL boatman (BIRD-light).

Default: offline checks — schema retrieval, gate, execute gold/gate SQL.
Optional: --llm to score propose_sql (needs API key; slow).

Asserts dual-output boundary: status_for_llm never includes dataframe/cell values.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pipeline"))

from boatman_sql import (  # noqa: E402
    execute_readonly,
    propose_sql,
    retrieve_schema_cards,
    validate_and_normalize_sql,
)

GOLDEN = REPO / "eval" / "boatman_golden.jsonl"
RESULTS = REPO / "eval" / "results"


def load_cases() -> list[dict]:
    cases = []
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            cases.append(json.loads(line))
    return cases


def check_status_has_no_cells(status: dict) -> bool:
    """Dual-output invariant: no dataframe / sample rows in LLM status."""
    banned = {"dataframe", "rows", "data", "preview", "sample"}
    return banned.isdisjoint(status.keys())


def eval_gate_case(case: dict) -> dict:
    sql = case["sql"]
    gate = validate_and_normalize_sql(sql)
    checks = []
    passed = True
    expect_ok = case.get("expect_gate_ok", True)
    if gate.ok != expect_ok:
        checks.append(f"FAIL gate ok={gate.ok} expected={expect_ok} ({gate.error})")
        passed = False
    else:
        checks.append(f"OK gate ok={gate.ok}")

    if case.get("expect_limit_injected"):
        if gate.injected_limit:
            checks.append("OK limit injected")
        else:
            checks.append("FAIL expected LIMIT injection")
            passed = False

    exec_status = None
    if case.get("expect_exec_ok") and gate.ok:
        result = execute_readonly(gate.sql)
        exec_status = result.status_for_llm()
        if not result.ok:
            checks.append(f"FAIL exec: {result.error}")
            passed = False
        else:
            checks.append(f"OK exec rows={result.row_count}")
        if not check_status_has_no_cells(exec_status):
            checks.append("FAIL status leaked cell keys")
            passed = False
        else:
            checks.append("OK dual-output status keys")

    return {
        "id": case["id"],
        "kind": "gate",
        "passed": passed,
        "checks": checks,
        "status": exec_status,
    }


def eval_retrieval_case(case: dict) -> dict:
    q = case["question"]
    cards = retrieve_schema_cards(q, top_k=8)
    names = [c["name"] for c in cards]
    expect = case.get("expect_tables_any") or []
    hit = any(t in names for t in expect) if expect else True
    checks = []
    passed = True
    if expect:
        if hit:
            checks.append(f"OK retrieval hit one of {expect} in {names[:5]}")
        else:
            checks.append(f"FAIL retrieval miss {expect}; got {names[:8]}")
            passed = False

    # Optional: execute gold SQL
    if case.get("gold_sql"):
        result = execute_readonly(case["gold_sql"])
        if not result.ok:
            checks.append(f"FAIL gold exec: {result.error}")
            passed = False
        else:
            checks.append(f"OK gold exec rows={result.row_count}")
            if not check_status_has_no_cells(result.status_for_llm()):
                checks.append("FAIL status leaked cell keys")
                passed = False
            else:
                checks.append("OK dual-output status keys")

    return {
        "id": case["id"],
        "kind": "retrieval",
        "passed": passed,
        "checks": checks,
        "retrieved": names,
    }


def eval_llm_case(case: dict) -> dict:
    q = case["question"]
    proposal = propose_sql(q)
    checks = []
    passed = True
    if proposal.error:
        checks.append(f"FAIL propose: {proposal.error}")
        return {"id": case["id"], "kind": "llm", "passed": False, "checks": checks}

    gate = validate_and_normalize_sql(proposal.sql)
    if not gate.ok:
        checks.append(f"FAIL proposed SQL gate: {gate.error}")
        passed = False
    else:
        checks.append("OK proposed SQL passes gate")

    expect = case.get("expect_tables_any") or []
    used = set(proposal.tables_used) | set(proposal.schema_cards_used)
    if expect and not any(t in used or t in proposal.sql for t in expect):
        checks.append(f"FAIL expected table signal {expect}; used={sorted(used)}")
        passed = False
    elif expect:
        checks.append("OK table signal present")

    if gate.ok:
        result = execute_readonly(gate.sql)
        if result.ok:
            checks.append(f"OK exec rows={result.row_count}")
        else:
            checks.append(f"FAIL exec: {result.error}")
            passed = False
        if not check_status_has_no_cells(result.status_for_llm()):
            checks.append("FAIL status leaked cell keys")
            passed = False

    return {
        "id": case["id"],
        "kind": "llm",
        "passed": passed,
        "checks": checks,
        "sql": proposal.sql,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--llm", action="store_true", help="Also score LLM propose_sql")
    parser.add_argument(
        "--json-out",
        type=Path,
        default=RESULTS / "boatman_latest.json",
    )
    args = parser.parse_args()

    cases = load_cases()
    results = []
    for case in cases:
        if "sql" in case and "question" not in case:
            results.append(eval_gate_case(case))
        else:
            results.append(eval_retrieval_case(case))
            if args.llm:
                results.append(eval_llm_case(case))

    passed = sum(1 for r in results if r["passed"])
    total = len(results)
    for r in results:
        status = "PASS" if r["passed"] else "FAIL"
        print(f"[{status}] {r['id']} ({r['kind']})")
        for c in r["checks"]:
            print(f"       {c}")

    report = {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "mode": "llm" if args.llm else "offline",
        "summary": {"passed": passed, "total": total, "pass_rate": passed / total if total else 0},
        "cases": results,
    }
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"\n=== Summary ===\nPass rate: {passed}/{total} ({passed / total:.0%})")
    print(f"Wrote {args.json_out}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
