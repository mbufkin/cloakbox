#!/usr/bin/env python3
"""Generate docs/schema_cards.yaml from cloakbox.duckdb (DIN-SQL schema linking catalog).

Never opens vault or mapping — cloakbox.duckdb read_only only.

Card enrichment follows Text-to-SQL research:
  - purpose / grain / use_when / avoid_when (schema linking cues)
  - synonyms (bidirectional / keyword retrieval boosts)
Safe campus/org sample values are looked up at propose-time
(see pipeline/boatman_sql.lookup_value_hints).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import duckdb
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pipeline"))

CLOAKBOX_PATH = Path(
    os.environ.get("CLOAKBOX_OUT_PATH", str(REPO / "data" / "cloakbox.duckdb"))
).expanduser().resolve()

OUT_PATH = REPO / "docs" / "schema_cards.yaml"

# Metadata for the synthetic example schema from make_example_vault.py.
# Replace / extend when you point Cloakbox at your own warehouse.
CARD_META: dict[str, dict[str, Any]] = {
    "students": {
        "purpose": "One row per student (tokenized id/name). GPA, grade_level, campus.",
        "grain": "one row per student",
        "use_when": "student counts, GPA, grade level, campus headcounts",
        "avoid_when": "assessment scores (use assessments) or course catalog (use courses)",
        "synonyms": ["student", "students", "gpa", "grade", "campus"],
    },
    "teachers": {
        "purpose": "One row per teacher (tokenized id/name). Department and campus.",
        "grain": "one row per teacher",
        "use_when": "teacher counts by department or campus",
        "avoid_when": "enrollment detail (use enrollments)",
        "synonyms": ["teacher", "teachers", "department", "staff"],
    },
    "courses": {
        "purpose": "Course catalog: id, name, subject, credits.",
        "grain": "one row per course",
        "use_when": "subjects, credits, course names",
        "synonyms": ["course", "courses", "subject", "credits"],
    },
    "enrollments": {
        "purpose": "Student×course enrollment with teacher, term, grade, campus.",
        "grain": "one row per enrollment",
        "use_when": "who is enrolled where; grades; term filters",
        "avoid_when": "assessment pass/fail (use assessments)",
        "synonyms": ["enrollment", "enrollments", "term", "grade", "roster"],
    },
    "assessments": {
        "purpose": "Student×course assessment score and passed flag.",
        "grain": "one row per assessment",
        "use_when": "scores, pass rates, who passed an assessment",
        "synonyms": ["assessment", "assessments", "score", "passed", "pass"],
    },
}


def _guess_purpose(name: str) -> str:
    meta = CARD_META.get(name) or {}
    if meta.get("purpose"):
        return str(meta["purpose"])
    return f"Table {name}."


def generate() -> dict:
    path = CLOAKBOX_PATH
    if not path.exists():
        raise FileNotFoundError(
            f"cloakbox not found: {path} — run: "
            "cd pipeline && python3 make_example_vault.py && python3 build_cloakbox.py build"
        )

    con = duckdb.connect(str(path), read_only=True)
    tables = [
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' ORDER BY 1"
        ).fetchall()
    ]

    cards = []
    for table in tables:
        cols = con.execute(
            "SELECT column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' AND table_name = ? "
            "ORDER BY ordinal_position",
            [table],
        ).fetchall()
        row_count = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        meta = CARD_META.get(table) or {}
        card: dict[str, Any] = {
            "name": table,
            "tier": "preferred",
            "purpose": _guess_purpose(table),
            "row_count": int(row_count),
            "columns": [{"name": c, "type": t} for c, t in cols],
        }
        for key in ("grain", "use_when", "avoid_when", "synonyms"):
            if meta.get(key):
                card[key] = meta[key]
        cards.append(card)
    con.close()

    cards.sort(key=lambda c: c["name"])
    return {
        "version": 2,
        "source": str(path),
        "notes": (
            "Schema cards for the SQL boatman (DIN-SQL linking). "
            "Tokens look like SUB_…, SNM_…, EMP_…, TCH_… — never decode them. "
            "Campus/department filter values are injected at propose-time via safe value linking."
        ),
        "tables": cards,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate boatman schema cards")
    parser.add_argument("-o", "--output", type=Path, default=OUT_PATH)
    args = parser.parse_args()

    doc = generate()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        yaml.safe_dump(doc, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    print(f"Wrote {args.output} ({len(doc['tables'])} tables)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
