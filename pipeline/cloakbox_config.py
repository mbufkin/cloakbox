"""
Cloakbox pipeline configuration — the "policy registry".

This is the ONE file you edit to point Cloakbox at your own warehouse. Everything the
build engine does is driven by the rules below, so adding a new table or column is a
config change, not a code change. That separation (policy vs. mechanism) is what makes
the system durable and auditable.

Pipeline shape
--------------
    vault.duckdb (read-only)  ->  build_cloakbox.py  ->  cloakbox.duckdb (sanitized, LLM-safe)
                                                     ->  mapping.duckdb (decode side, ISOLATED)

How each column is decided (first match wins)
---------------------------------------------
  1. EXPLICIT_OVERRIDES[(table, column_lower)]   highest priority, surgical control
  2. first matching pattern in COLUMN_RULES      global, regex-based
  3. default: "keep"                             fail-OPEN here is acceptable ONLY because
                                                 the residual-PII scan in `validate`
                                                 fails CLOSED as a backstop.

Actions
-------
  "keep"            copy the value unchanged (safe analytical payload)
  "drop"            omit the column entirely (e.g. raw email addresses)
  ("token", DOM)    replace value with a deterministic token in domain DOM

The example below is wired to the synthetic schema produced by
`make_example_vault.py` so you can run the whole pipeline end-to-end with zero real
data. Replace the rules with your own once you point VAULT_PATH at a real warehouse.
"""

import os
import re

# ---------------------------------------------------------------------------
# Paths. Every path is overridable via an environment variable so that secrets
# and large data files never have to be hard-coded or committed.
# ---------------------------------------------------------------------------

# The real warehouse (the "vault"). Opened READ-ONLY — Cloakbox never writes to it.
# Defaults to the synthetic example vault so `make_example_vault.py` works out of the box.
VAULT_PATH = os.environ.get(
    "CLOAKBOX_VAULT_PATH",
    os.path.join(os.path.dirname(__file__), "..", "data", "vault.duckdb"),
)

# The sanitized output an LLM is allowed to see. This is the ONLY file the
# read-only MCP gateway should ever open.
CLOAKBOX_PATH = os.environ.get(
    "CLOAKBOX_OUT_PATH",
    os.path.join(os.path.dirname(__file__), "..", "data", "cloakbox.duckdb"),
)

# The decode side: token -> real value. This MUST live somewhere the LLM / MCP
# process cannot reach. Default is OUTSIDE the repo, in a restricted home dir.
DECODE_DIR = os.environ.get(
    "CLOAKBOX_DECODE_DIR", os.path.expanduser("~/.cloakbox_vault")
)
MAPPING_PATH = os.path.join(DECODE_DIR, "mapping.duckdb")
SALT_FILE = os.path.join(DECODE_DIR, "salt.txt")

# k-anonymity threshold: the `validate` step reports any quasi-identifier group
# that maps to fewer than this many distinct subjects.
K_ANONYMITY = int(os.environ.get("CLOAKBOX_K", "5"))

# How many hex chars of the hash to keep per token. 12 hex = 48 bits, which is
# collision-safe for millions of rows while staying short and human-readable.
TOKEN_HEX_LEN = 12

# ---------------------------------------------------------------------------
# Token domains -> the human-readable prefix that appears in the sanitized data.
# Keeping domains SEPARATE (and mixing the domain name into the hash) means a
# subject's ID token and NAME token are mathematically unrelated, so one can
# never be used to reconstruct the other.
# ---------------------------------------------------------------------------
DOMAIN_PREFIX = {
    "subject_id": "SUB",    # the primary entity you want to count/join on (student, patient, customer)
    "subject_name": "SNM",  # that entity's personal name fields
    "staff_id": "EMP",      # staff / employee identifiers
    "staff_name": "TCH",    # staff / employee names
}

# ---------------------------------------------------------------------------
# Tables to skip entirely (e.g. malformed dumps, staging junk, anything you have
# not classified yet). Anything NOT listed here is mirrored into the cloakbox.
# ---------------------------------------------------------------------------
EXCLUDE_TABLES = set()

# Tables that contain sensitive attributes (e.g. ethnicity, disability, health
# status) which you keep row-level but want flagged. The build prints a
# [RESTRICTED] marker and the k-anonymity report focuses here. (Marking only;
# cloud-vs-local gating is a policy you enforce at the gateway.)
RESTRICTED_TABLES = set()

# ---------------------------------------------------------------------------
# Global column rules. ORDER MATTERS: the first matching pattern wins. Each entry
# is (compiled_regex, action). Regexes are matched against the lower-cased,
# whitespace-stripped column name.
#
# WHY regex-first: the same identifier shows up under many spellings across many
# tables (student_number, StudentNumber, "Student #", student_no). One rule set
# covers them all and keeps working for tables you have not seen yet.
# ---------------------------------------------------------------------------
def _rx(pattern):
    return re.compile(pattern, re.IGNORECASE)


COLUMN_RULES = [
    # 1) Emails -> drop. Rarely needed for analytics and high-risk to expose.
    (_rx(r"e-?mail"), "drop"),

    # 2) Staff / teacher NAMES -> staff_name token.
    #    Must come BEFORE the generic name rule so "teacher_first_name" is
    #    classified as staff, not subject.
    (_rx(r"(teacher|staff|instructor|employee).*name"), ("token", "staff_name")),

    # 3) Staff / teacher IDENTIFIERS -> staff_id token.
    (_rx(r"(teacher|staff|instructor|employee).*(id|number|no)\b|^ein$"), ("token", "staff_id")),

    # 4) Subject IDENTIFIERS -> subject_id token (student/patient/customer id).
    (_rx(r"(student|subject|patient|customer).*(id|number|no)\b"), ("token", "subject_id")),

    # 5) Subject NAMES -> subject_name token.
    #    NOTE: course_name / campus_name etc. do NOT match because they lack the
    #    first/last/full qualifier and are not a bare "*_name" person field.
    (_rx(r"(student|subject|patient|customer).*name|^(first|last|middle|full).?name$"),
     ("token", "subject_name")),

    # 6) Everything else -> keep.
]

# ---------------------------------------------------------------------------
# Explicit per-(table, column) overrides. Use sparingly — only where the global
# rules would guess wrong. The column key is lower-cased.
# ---------------------------------------------------------------------------
EXPLICIT_OVERRIDES = {
    # Example: a contact table where we keep the staff id as a join key but drop name+email.
    # ("staff_directory", "ein"): ("token", "staff_id"),
    # ("staff_directory", "name"): "drop",
}

# ---------------------------------------------------------------------------
# Quasi-identifier detection for the k-anonymity report. A column is treated as a
# QI if its (lower-cased) name matches one of these. The report flags any QI
# combination that maps to fewer than K distinct subjects within a table that
# also has a subject token — i.e. rows that could re-identify someone by
# combining "innocent" columns.
# ---------------------------------------------------------------------------
QI_PATTERNS = [
    _rx(r"grade|age|year_of_birth|dob"),
    _rx(r"school|campus|site|location|region|zip|postal"),
    _rx(r"course|subject|cluster|program|department"),
    _rx(r"gender|sex|ethnic|race|language|disab"),
]

# ---------------------------------------------------------------------------
# Report definitions for the equivalence check (optional but recommended).
#
# These let `equivalence_check.py` prove that real reports return identical
# numbers on the vault and the sanitized box. Use "{db}" where the table's
# database (vault / box) should go.
#
#   AGG_REPORTS      output has NO identity label -> numbers must match exactly.
#   RELABEL_REPORTS  output is labelled by a tokenized column -> we relabel the
#                    vault through the mapping and require an exact match.
#
# The examples below match the synthetic schema from make_example_vault.py.
# Replace them with your own real reports.
# ---------------------------------------------------------------------------
AGG_REPORTS = {
    "passed assessments per course":
        "SELECT course_id, count(*) c FROM {db}.assessments WHERE passed GROUP BY 1",
    "distinct subjects per campus":
        "SELECT campus, count(DISTINCT student_id) c FROM {db}.students GROUP BY 1",
    "enrollments joined to courses, count per subject area":
        "SELECT c.subject, count(*) c "
        "FROM {db}.enrollments e JOIN {db}.courses c USING (course_id) GROUP BY 1",
}

# Each relabel report: name -> dict(table, label_col, domain, sql_box, sql_vault_template).
# `{label}` in the vault template is replaced by the mapping-relabelled column.
RELABEL_REPORTS = {
    "distinct subjects per teacher": {
        "domain": "staff_name",
        "label_col": "teacher_name",
        "box": "SELECT teacher_name AS label, count(DISTINCT student_id) c "
               "FROM box.enrollments GROUP BY 1",
        "vault": "SELECT m.token AS label, count(DISTINCT e.student_id) c "
                 "FROM vault.enrollments e "
                 "LEFT JOIN map.token_map m "
                 "  ON m.domain='staff_name' AND m.original_value = e.teacher_name "
                 "GROUP BY 1",
    },
}


def classify_column(table_name: str, column_name: str):
    """Return the action for a column: 'keep', 'drop', or ('token', domain)."""
    key = (table_name, column_name.strip().lower())
    if key in EXPLICIT_OVERRIDES:
        return EXPLICIT_OVERRIDES[key]
    name = column_name.strip().lower()
    for rx, action in COLUMN_RULES:
        if rx.search(name):
            return action
    return "keep"


def is_qi(column_name: str) -> bool:
    name = column_name.strip().lower()
    return any(rx.search(name) for rx in QI_PATTERNS)
