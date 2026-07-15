"""SQL boatman core: schema cards, SELECT-only gate, read-only execute, LLM propose.

Dual-output pattern (Vanna / research plan):
  - LLM sees schema cards + status/schema feedback only — never result cell values.
  - UI / caller receives the dataframe for a separate results pane.

Boundary: opens data/cloakbox.duckdb read_only only. Never vault or mapping.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent
CLOAKBOX_PATH = Path(
    os.environ.get(
        "CLOAKBOX_OUT_PATH",
        str(REPO_ROOT / "data" / "cloakbox.duckdb"),
    )
).expanduser().resolve()
SCHEMA_CARDS_PATH = REPO_ROOT / "docs" / "schema_cards.yaml"
LOG_PATH = REPO_ROOT / "logs" / "boatman_queries.jsonl"
DEFAULT_LIMIT = 500
QUERY_TIMEOUT_S = 30

# Default: local Ollama on this Mac. Override with BOATMAN_BACKEND=nim for cloud.
OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
OLLAMA_DEFAULT_MODEL = "qwen3.6:latest"  # ~24GB local Qwen; strongest SQL option on this Mac
# Alternatives already pulled: qwen-48k:latest, qwen-64k:latest, gemma4:31b-mlx, gemma4:26b

NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
NVIDIA_MODEL_CANDIDATES = [
    "nvidia/nemotron-3-super-120b-a12b",
    "meta/llama-3.3-70b-instruct",
    "nvidia/nemotron-3-nano-30b-a3b",
]
NVIDIA_ENV_PATHS = (
    REPO_ROOT / ".env",  # project overrides first
    Path.home() / "Desktop" / "choros" / ".env",
)

SYSTEM_PROMPT = """You are a DuckDB SQL boatman for Cloakbox (sanitized analytics DB).

Your job: propose ONE read-only SELECT query. You will NOT receive result rows —
only schema cards, optional value hints, and later status/schema feedback.
A separate UI shows the data.

Rules:
1. Use ONLY tables/columns from the provided schema cards. Never invent names.
2. Read each card's grain / use_when / avoid_when before choosing a table.
3. Unique student/teacher headcounts → COUNT(DISTINCT student_id) / teacher_id.
4. Campus filters: use ILIKE '%…%' for partial names. Prefer Value hints when present.
5. Prefer aggregates (COUNT, SUM, GROUP BY) or LIMIT. Avoid unbounded SELECT *.
6. Identifiers may be tokens (SUB_…, SNM_…, EMP_…, TCH_…) — treat as opaque strings.
7. DuckDB SQL dialect. Single statement only. No DDL/DML/ATTACH/COPY/INSTALL.
8. Reply with RAW JSON only. No markdown fences. No <think> blocks. No prose before/after.
{"sql":"...","tables_used":["..."],"rationale":"one short sentence","confidence":0.0-1.0}
"""

# Few-shot examples for the synthetic Cloakbox schema (make_example_vault.py).
FEW_SHOT: list[dict[str, str]] = [{'q': 'How many students are at each campus?', 'a': '{"sql": "SELECT campus, COUNT(*) AS student_count FROM students GROUP BY campus ORDER BY student_count DESC", "tables_used": ["students"], "rationale": "students is one row per student with campus.", "confidence": 0.95}'}, {'q': 'average assessment score by subject', 'a': '{"sql": "SELECT c.subject, ROUND(AVG(a.score), 2) AS avg_score FROM assessments a JOIN courses c USING (course_id) GROUP BY c.subject ORDER BY avg_score DESC", "tables_used": ["assessments", "courses"], "rationale": "Join assessments to courses for subject, then average score.", "confidence": 0.9}'}, {'q': 'how many students at west campus passed an assessment', 'a': '{"sql": "SELECT COUNT(DISTINCT s.student_id) AS students_passed FROM students s JOIN assessments a USING (student_id) WHERE a.passed AND s.campus ILIKE \'%West%\'", "tables_used": ["students", "assessments"], "rationale": "COUNT DISTINCT students who passed; ILIKE for campus from value hints.", "confidence": 0.92}'}, {'q': 'List teachers by department.', 'a': '{"sql": "SELECT department, COUNT(*) AS teacher_count FROM teachers GROUP BY department ORDER BY teacher_count DESC", "tables_used": ["teachers"], "rationale": "teachers carries department at teacher grain.", "confidence": 0.95}'}]


# ---------------------------------------------------------------------------# ---------------------------------------------------------------------------
# Schema cards + retrieval (keyword linking — light DIN-SQL schema link)
# ---------------------------------------------------------------------------

# Intent synonyms expand the question before scoring (bidirectional linking cue).
QUESTION_SYNONYMS: dict[str, list[str]] = {
    "student": ["student_id", "students"],
    "students": ["student_id", "students"],
    "teacher": ["teacher_id", "teachers"],
    "teachers": ["teacher_id", "teachers"],
    "passed": ["passed", "assessments", "score"],
    "pass": ["passed", "assessments"],
    "score": ["score", "assessments"],
    "campus": ["campus", "students", "teachers"],
    "school": ["campus", "students"],
    "course": ["course_id", "courses", "course_name"],
    "subject": ["subject", "courses"],
    "enrollment": ["enrollments", "term", "grade"],
    "unique": ["distinct", "student_id"],
}

# Campus/org columns only — never student/teacher name tokens (safe value linking).
SAFE_VALUE_LOOKUPS: list[tuple[str, str]] = [
    ("students", "campus"),
    ("teachers", "campus"),
    ("enrollments", "campus"),
    ("teachers", "department"),
    ("courses", "subject"),
    ("enrollments", "term"),
]


_STOPWORDS = {
    "the", "and", "for", "that", "with", "from", "how", "many", "number", "of",
    "at", "got", "an", "a", "by", "each", "show", "list", "what", "which", "who",
    "are", "is", "in", "to", "or", "on", "per", "all", "did", "does", "have",
    "has", "were", "was", "been", "their", "they", "this", "those", "these",
}
_DOMAIN_WORDS = {
    "senior", "seniors", "student", "students", "teacher", "teachers", "ibc",
    "ibcs", "cert", "certs", "certification", "campus", "school", "cte", "ci",
    "program", "enrollment", "passed", "earned", "attempt", "attempts", "unique",
    "count", "total", "summary", "summarize", "list", "show", "need", "needs",
    "documentation", "test", "course", "cost", "district", "tea", "af",
}


def load_schema_cards(path: Path = SCHEMA_CARDS_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        raise FileNotFoundError(
            f"Missing {path}. Run: python scripts/generate_schema_cards.py"
        )
    import yaml

    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    return list(doc.get("tables") or [])


def _tokenize(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9_]+", text.lower()) if len(t) > 2}


def expand_question_tokens(question: str) -> set[str]:
    """Expand NL tokens with intent synonyms before schema scoring."""
    toks = _tokenize(question)
    expanded = set(toks)
    for t in toks:
        for syn in QUESTION_SYNONYMS.get(t, []):
            expanded |= _tokenize(syn)
    return expanded


def candidate_entity_phrases(question: str) -> list[str]:
    """Extract likely campus/org phrases from the question (DIN-SQL value ID).

    Best practice: identify cell-value mentions in NL before SQL generation,
    then ground them against DISTINCT values in safe lookup columns.
    """
    phrases: list[str] = []
    for m in re.finditer(r"['\"]([^'\"]{2,80})['\"]", question):
        phrases.append(m.group(1).strip())

    # Tokens keeping order; drop stopwords for n-gram building.
    raw = re.findall(r"[A-Za-z0-9']+", question)
    keep = [t for t in raw if t.lower() not in _STOPWORDS]
    lower_keep = [t.lower() for t in keep]

    for n in (3, 2):
        for i in range(len(keep) - n + 1):
            window = lower_keep[i : i + n]
            # Skip pure domain windows ("senior ibc", "got ibc")
            if all(w in _DOMAIN_WORDS for w in window):
                continue
            # Prefer windows that include at least one non-domain token
            if any(w not in _DOMAIN_WORDS for w in window):
                phrases.append(" ".join(keep[i : i + n]))

    # Single proper-looking tokens (e.g. a campus nickname) that aren't domain words
    for t in keep:
        tl = t.lower()
        if len(tl) >= 5 and tl not in _DOMAIN_WORDS and tl not in _STOPWORDS:
            phrases.append(t)

    # Dedupe preserving order
    seen: set[str] = set()
    out: list[str] = []
    for p in phrases:
        key = p.lower().strip()
        if key and key not in seen:
            seen.add(key)
            out.append(p.strip())
    return out[:12]


def lookup_value_hints(
    question: str,
    *,
    limit_per_col: int = 8,
) -> list[dict[str, Any]]:
    """Ground entity phrases to real campus/school names (FERPA-safe).

    Only queries org/campus display columns — never student or teacher name fields.
    Pattern: DIN-SQL / CHESS cell-value retrieval without leaking row samples of people.

    Longer phrases win: multi-word campus phrases before bare surname tokens
    so unrelated schools sharing a substring do not crowd the intended campus.
    """
    phrases = candidate_entity_phrases(question)
    if not phrases:
        return []
    if not CLOAKBOX_PATH.exists():
        return []

    # Longest phrases first (more specific grounding)
    phrases_sorted = sorted(phrases, key=lambda p: (-len(p.split()), -len(p)))

    hints: list[dict[str, Any]] = []
    try:
        con = duckdb.connect(str(CLOAKBOX_PATH), read_only=True)
    except Exception:
        return []

    try:
        for table, column in SAFE_VALUE_LOOKUPS:
            matched: list[str] = []
            matched_set: set[str] = set()
            for phrase in phrases_sorted:
                # Prefer multi-token phrases; skip 1-token once we have a hit
                if matched and len(phrase.split()) < 2:
                    continue
                esc = (
                    phrase.replace("\\", "\\\\")
                    .replace("%", "\\%")
                    .replace("_", "\\_")
                )
                try:
                    rows = con.execute(
                        f'SELECT DISTINCT "{column}" FROM "{table}" '
                        f'WHERE "{column}" ILIKE ? ESCAPE \'\\\' '
                        f'ORDER BY 1 LIMIT ?',
                        [f"%{esc}%", limit_per_col],
                    ).fetchall()
                except Exception:
                    continue
                for (val,) in rows:
                    s = str(val) if val is not None else ""
                    if s and s not in matched_set:
                        # If we already matched via a multi-word phrase, drop
                        # weaker substring-only hits that don't contain the phrase.
                        if matched and len(phrase.split()) >= 2:
                            if phrase.lower() not in s.lower():
                                continue
                        matched_set.add(s)
                        matched.append(s)
                if len(matched) >= limit_per_col:
                    break
            if matched:
                hints.append(
                    {
                        "table": table,
                        "column": column,
                        "matched_values": matched[:limit_per_col],
                        "phrases": phrases[:6],
                    }
                )
    finally:
        con.close()
    return hints


def format_value_hints(hints: list[dict[str, Any]]) -> str:
    if not hints:
        return ""
    lines = [
        "Value hints (use these exact strings or ILIKE substrings for filters; "
        "org/campus names only — not people):"
    ]
    for h in hints:
        vals = ", ".join(repr(v) for v in h["matched_values"])
        lines.append(f"- {h['table']}.{h['column']}: {vals}")
    return "\n".join(lines)


def retrieve_schema_cards(
    question: str,
    cards: list[dict[str, Any]] | None = None,
    *,
    top_k: int = 8,
    include_raw: bool = False,
) -> list[dict[str, Any]]:
    """Score table cards by keyword + synonym + column overlap; prefer preferred tier."""
    cards = cards if cards is not None else load_schema_cards()
    q_toks = expand_question_tokens(question)
    if not q_toks:
        preferred = [c for c in cards if c.get("tier") == "preferred"]
        return preferred[:top_k]

    q_lower = question.lower()
    wants_students = "student" in q_lower
    wants_teachers = "teacher" in q_lower
    wants_scores = any(w in q_lower for w in ("score", "assessment", "passed", "pass"))
    wants_campus = any(w in q_lower for w in ("campus", "school"))

    scored: list[tuple[float, dict[str, Any]]] = []
    for card in cards:
        if card.get("tier") != "preferred" and not include_raw:
            continue
        syn_blob = " ".join(card.get("synonyms") or [])
        blob = " ".join(
            [
                card.get("name", ""),
                card.get("purpose", ""),
                card.get("grain", ""),
                card.get("use_when", ""),
                card.get("avoid_when", ""),
                syn_blob,
                " ".join(col["name"] for col in card.get("columns") or []),
            ]
        )
        c_toks = _tokenize(blob)
        overlap = len(q_toks & c_toks)
        name = card.get("name", "").lower()
        name_hit = sum(1 for t in q_toks if t in name)
        syn_hit = len(q_toks & _tokenize(syn_blob))
        score = overlap + 2.0 * name_hit + 1.5 * syn_hit
        if card.get("tier") == "preferred":
            score += 0.5

        if wants_students and name == "students":
            score += 2.0
        if wants_teachers and name == "teachers":
            score += 2.0
        if wants_scores and name == "assessments":
            score += 3.0
        if wants_campus and name in ("students", "teachers", "enrollments"):
            score += 1.0
        if ("course" in q_lower or "subject" in q_lower) and name == "courses":
            score += 2.0

        if score > 0:
            scored.append((score, card))

    scored.sort(key=lambda x: (-x[0], x[1].get("name", "")))
    if not scored:
        preferred = [c for c in cards if c.get("tier") == "preferred"]
        return preferred[:top_k]
    return [c for _, c in scored[:top_k]]


def format_schema_cards_for_prompt(cards: list[dict[str, Any]]) -> str:
    """Compact schema-as-text for the boatman (no row samples of people)."""
    parts: list[str] = []
    for card in cards:
        cols = ", ".join(
            f"{c['name']}:{c['type']}" for c in (card.get("columns") or [])
        )
        lines = [
            f"- {card['name']} ({card.get('tier', '?')}, ~{card.get('row_count', '?')} rows)",
            f"  purpose: {card.get('purpose', '')}",
        ]
        if card.get("grain"):
            lines.append(f"  grain: {card['grain']}")
        if card.get("use_when"):
            lines.append(f"  use_when: {card['use_when']}")
        if card.get("avoid_when"):
            lines.append(f"  avoid_when: {card['avoid_when']}")
        lines.append(f"  columns: {cols}")
        parts.append("\n".join(lines))
    return "\n".join(parts)


def schema_feedback_for_tables(
    table_names: list[str],
    cards: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Status/schema-only feedback for repair — no cell values."""
    cards = cards if cards is not None else load_schema_cards()
    by_name = {c["name"]: c for c in cards}
    out = []
    for name in table_names:
        card = by_name.get(name)
        if not card:
            out.append({"name": name, "error": "unknown table"})
            continue
        out.append(
            {
                "name": name,
                "columns": [
                    {"name": c["name"], "type": c["type"]}
                    for c in (card.get("columns") or [])
                ],
            }
        )
    return {"tables": out}


# ---------------------------------------------------------------------------
# SQL gate (OWASP: treat LLM SQL as untrusted)
# ---------------------------------------------------------------------------

BLOCKED_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Copy,
    exp.Merge,
    exp.Grant,
    exp.Revoke,
)


@dataclass
class GateResult:
    ok: bool
    sql: str
    error: str | None = None
    injected_limit: bool = False


def validate_and_normalize_sql(
    sql: str,
    *,
    default_limit: int = DEFAULT_LIMIT,
) -> GateResult:
    """Parse DuckDB SQL; allow a single SELECT/WITH; optionally inject LIMIT."""
    text = (sql or "").strip().rstrip(";")
    if not text:
        return GateResult(ok=False, sql=text, error="Empty SQL")

    # Hard string bans (defense in depth before AST)
    upper = text.upper()
    for bad in (
        "ATTACH ",
        "DETACH ",
        "INSTALL ",
        "LOAD ",
        "COPY ",
        "EXPORT ",
        "IMPORT ",
        "PRAGMA ",
        "CALL ",
        "EXECUTE ",
        "DROP ",
        "DELETE ",
        "UPDATE ",
        "INSERT ",
        "CREATE ",
        "ALTER ",
        "TRUNCATE ",
        "MERGE ",
    ):
        if bad in upper:
            return GateResult(ok=False, sql=text, error=f"Forbidden keyword: {bad.strip()}")

    try:
        statements = sqlglot.parse(text, read="duckdb")
    except ParseError as exc:
        return GateResult(ok=False, sql=text, error=f"Parse error: {exc}")

    if not statements or statements == [None]:
        return GateResult(ok=False, sql=text, error="Could not parse SQL")
    if len(statements) != 1:
        return GateResult(ok=False, sql=text, error="Only a single statement is allowed")

    tree = statements[0]
    if tree is None:
        return GateResult(ok=False, sql=text, error="Empty parse tree")

    for node_type in BLOCKED_TYPES:
        if list(tree.find_all(node_type)):
            return GateResult(
                ok=False, sql=text, error=f"Disallowed statement type: {node_type.__name__}"
            )

    # Must be Select (possibly under With)
    select = tree if isinstance(tree, exp.Select) else tree.find(exp.Select)
    if select is None:
        return GateResult(ok=False, sql=text, error="Only SELECT / WITH…SELECT is allowed")

    injected = False
    has_limit = select.args.get("limit") is not None
    has_agg = bool(list(select.find_all(exp.AggFunc)))
    has_group = select.args.get("group") is not None
    # Inject LIMIT on non-aggregate unbounded selects
    if not has_limit and not (has_agg and has_group) and not has_agg:
        select = select.limit(default_limit)
        injected = True
        # Rebuild: if original was WITH, keep CTE wrapper
        if isinstance(tree, exp.With):
            tree.set("this", select)
            normalized = tree.sql(dialect="duckdb")
        else:
            normalized = select.sql(dialect="duckdb")
    else:
        normalized = tree.sql(dialect="duckdb")

    return GateResult(ok=True, sql=normalized, injected_limit=injected)


# ---------------------------------------------------------------------------
# Execute (read_only) + audit log — results for UI only
# ---------------------------------------------------------------------------


@dataclass
class ExecuteResult:
    ok: bool
    sql: str
    row_count: int = 0
    columns: list[str] = field(default_factory=list)
    dtypes: list[str] = field(default_factory=list)
    error: str | None = None
    elapsed_ms: float = 0.0
    # DataFrame kept for UI — never pass to LLM
    dataframe: Any = None

    def status_for_llm(self) -> dict[str, Any]:
        """Schema/status only — dual-output boundary."""
        return {
            "ok": self.ok,
            "row_count": self.row_count,
            "columns": self.columns,
            "dtypes": self.dtypes,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
        }


def _audit(record: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    record = {**record, "timestamp": datetime.now(timezone.utc).isoformat()}
    # Never log cell values
    record.pop("dataframe", None)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, default=str) + "\n")


def execute_readonly(
    sql: str,
    *,
    cloakbox_path: Path = CLOAKBOX_PATH,
    default_limit: int = DEFAULT_LIMIT,
) -> ExecuteResult:
    """Validate, run against cloakbox.duckdb read_only, return UI dataframe + LLM status."""
    gate = validate_and_normalize_sql(sql, default_limit=default_limit)
    if not gate.ok:
        _audit({"sql": sql, "ok": False, "error": gate.error, "stage": "gate"})
        return ExecuteResult(ok=False, sql=sql, error=gate.error)

    if not cloakbox_path.exists():
        err = f"cloakbox not found: {cloakbox_path}"
        _audit({"sql": gate.sql, "ok": False, "error": err, "stage": "connect"})
        return ExecuteResult(ok=False, sql=gate.sql, error=err)

    t0 = time.perf_counter()
    try:
        con = duckdb.connect(str(cloakbox_path), read_only=True)
        try:
            # DuckDB statement timeout via pragma when available
            try:
                con.execute(f"SET statement_timeout = '{QUERY_TIMEOUT_S}s'")
            except Exception:
                pass
            df = con.execute(gate.sql).df()
        finally:
            con.close()
    except Exception as exc:
        elapsed = (time.perf_counter() - t0) * 1000
        _audit(
            {
                "sql": gate.sql,
                "ok": False,
                "error": str(exc),
                "stage": "execute",
                "elapsed_ms": elapsed,
                "injected_limit": gate.injected_limit,
            }
        )
        return ExecuteResult(
            ok=False, sql=gate.sql, error=str(exc), elapsed_ms=elapsed
        )

    elapsed = (time.perf_counter() - t0) * 1000
    # Cap rows defensively even if LIMIT was bypassed
    if len(df) > default_limit:
        df = df.head(default_limit)

    result = ExecuteResult(
        ok=True,
        sql=gate.sql,
        row_count=len(df),
        columns=[str(c) for c in df.columns],
        dtypes=[str(t) for t in df.dtypes],
        elapsed_ms=elapsed,
        dataframe=df,
    )
    _audit(
        {
            "sql": gate.sql,
            "ok": True,
            "row_count": result.row_count,
            "columns": result.columns,
            "dtypes": result.dtypes,
            "elapsed_ms": elapsed,
            "injected_limit": gate.injected_limit,
            "stage": "execute",
        }
    )
    return result


# ---------------------------------------------------------------------------
# LLM boatman (propose SQL only)
# ---------------------------------------------------------------------------


@dataclass
class Proposal:
    sql: str
    tables_used: list[str]
    rationale: str
    confidence: float
    raw: str = ""
    schema_cards_used: list[str] = field(default_factory=list)
    error: str | None = None


def load_dotenv(*paths: Path) -> dict[str, str]:
    merged: dict[str, str] = {}
    for path in paths:
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            merged[key.strip()] = val.strip().strip('"').strip("'")
    for key, val in merged.items():
        os.environ[key] = val
    return merged


def llm_config() -> dict[str, str]:
    """Resolve LLM settings. Default backend is local Ollama on this Mac."""
    env = load_dotenv(*NVIDIA_ENV_PATHS)
    backend = (env.get("BOATMAN_BACKEND") or "ollama").strip().lower()

    if backend == "nim":
        api_key = env.get("LLM_API_KEY") or env.get("NVIDIA_API_KEY") or ""
        base = env.get("LLM_BASE_URL", NVIDIA_BASE_URL)
        if "nvidia" not in base:
            base = NVIDIA_BASE_URL
        model = env.get("NVIDIA_MODEL") or env.get("LLM_MODEL") or NVIDIA_MODEL_CANDIDATES[0]
        if not model.startswith(("nvidia/", "meta/", "mistralai/")):
            model = NVIDIA_MODEL_CANDIDATES[0]
        return {
            "backend": "nim",
            "base_url": base.rstrip("/"),
            "api_key": api_key,
            "model": model,
        }

    # Local Ollama (OpenAI-compatible). No real API key required.
    return {
        "backend": "ollama",
        "base_url": (env.get("OLLAMA_BASE_URL") or OLLAMA_BASE_URL).rstrip("/"),
        "api_key": env.get("OLLAMA_API_KEY") or "ollama",
        "model": env.get("OLLAMA_MODEL") or env.get("BOATMAN_MODEL") or OLLAMA_DEFAULT_MODEL,
    }


def list_ollama_models() -> list[str]:
    """Return locally available Ollama model names (best-effort)."""
    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []


def _ollama_chat(*, model: str, system: str, user: str) -> str:
    """Call native Ollama /api/chat with thinking disabled.

    OpenAI-compat leaves content empty for Qwen3 thinking models (answer goes
    into `reasoning`). Native API + think=false returns JSON in message.content.
    """
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": False,
        "think": False,
        "options": {"temperature": 0.1, "num_predict": 1200},
    }
    req = urllib.request.Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data.get("message") or {}
    content = (msg.get("content") or "").strip()
    if content:
        return content
    # Defensive: some builds may still put the answer in thinking.
    return (msg.get("thinking") or "").strip()


def _nim_chat(*, base_url: str, api_key: str, model: str, system: str, user: str) -> str:
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": 0.1,
        "max_tokens": 1200,
        "stream": False,
    }
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    msg = data["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    if content:
        return content
    return (msg.get("reasoning") or msg.get("reasoning_content") or "").strip()


def _chat_completion(*, cfg: dict[str, str], system: str, user: str) -> str:
    """Dispatch to Ollama native API or NIM OpenAI-compat based on backend."""
    if cfg.get("backend") == "ollama":
        return _ollama_chat(model=cfg["model"], system=system, user=user)
    return _nim_chat(
        base_url=cfg["base_url"],
        api_key=cfg["api_key"],
        model=cfg["model"],
        system=system,
        user=user,
    )


def _extract_json(text: str) -> dict[str, Any]:
    """Parse boatman JSON from messy local-model output.

    Local models (especially Qwen3 / Gemma) often wrap answers in
    <think>…</think>, markdown fences, or emit bare SQL. Strip those
    before json.loads; if JSON is still missing, accept a raw SELECT.
    """
    text = (text or "").strip()
    if not text:
        raise ValueError("empty model response")

    # Drop chain-of-thought / thinking blocks common in Qwen3 etc.
    text = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"<thinking>[\s\S]*?</thinking>", "", text, flags=re.IGNORECASE).strip()

    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text)
    if fence:
        text = fence.group(1).strip()
    else:
        # Bare SQL in a fence — wrap into the expected JSON shape
        sql_fence = re.search(r"```(?:sql)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
        if sql_fence and sql_fence.group(1).strip().upper().startswith(("SELECT", "WITH")):
            return {
                "sql": sql_fence.group(1).strip().rstrip(";"),
                "tables_used": [],
                "rationale": "Parsed from fenced SQL (model skipped JSON).",
                "confidence": 0.5,
            }
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1].strip()
        elif text.upper().startswith(("SELECT", "WITH")):
            return {
                "sql": text.rstrip(";"),
                "tables_used": [],
                "rationale": "Parsed from bare SQL (model skipped JSON).",
                "confidence": 0.5,
            }

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        # Last resort: find a SELECT/WITH anywhere in the leftover text
        m = re.search(r"(?is)\b(SELECT|WITH)\b[\s\S]+", text)
        if m:
            return {
                "sql": m.group(0).strip().rstrip(";"),
                "tables_used": [],
                "rationale": "Extracted SQL after JSON parse failed.",
                "confidence": 0.4,
            }
        raise ValueError(f"Could not parse model output as JSON or SQL: {exc}") from exc


def build_user_prompt(
    question: str,
    cards: list[dict[str, Any]],
    *,
    repair: dict[str, Any] | None = None,
    value_hints: list[dict[str, Any]] | None = None,
) -> str:
    schema_block = format_schema_cards_for_prompt(cards)
    shots = "\n\n".join(
        f"Example question: {s['q']}\nExample response: {s['a']}" for s in FEW_SHOT
    )
    hint_block = format_value_hints(value_hints or [])
    if hint_block:
        hint_block = "\n\n" + hint_block
    repair_block = ""
    if repair:
        # Status/schema only — never include cell values of query results
        repair_block = (
            "\n\nPrevious attempt failed. Fix the SQL using this feedback only "
            "(no result rows are available):\n"
            + json.dumps(repair, indent=2)
        )
    return (
        f"{shots}\n\n"
        f"Schema cards:\n{schema_block}"
        f"{hint_block}\n\n"
        f"Question: {question}"
        f"{repair_block}\n\n"
        "Respond with JSON only."
    )


def propose_sql(
    question: str,
    *,
    include_raw: bool = False,
    repair: dict[str, Any] | None = None,
    cards: list[dict[str, Any]] | None = None,
) -> Proposal:
    """Ask the LLM for SQL. Returns a Proposal — does not execute."""
    all_cards = cards if cards is not None else load_schema_cards()
    linked = retrieve_schema_cards(
        question, all_cards, top_k=8, include_raw=include_raw
    )
    # DIN-SQL / CHESS: ground NL entity mentions to real campus/org strings.
    value_hints = lookup_value_hints(question)
    cfg = llm_config()
    # Ollama accepts any placeholder key; NIM needs a real API key.
    if cfg.get("backend") == "nim" and not cfg.get("api_key"):
        return Proposal(
            sql="",
            tables_used=[],
            rationale="",
            confidence=0.0,
            error="No LLM_API_KEY (set BOATMAN_BACKEND=ollama for local, or add key for NIM)",
            schema_cards_used=[c["name"] for c in linked],
        )

    user = build_user_prompt(
        question, linked, repair=repair, value_hints=value_hints
    )
    # Ollama: only the selected local model. NIM: try configured model then cloud fallbacks.
    if cfg.get("backend") == "ollama":
        models = [cfg["model"]]
    else:
        models = [cfg["model"], *[m for m in NVIDIA_MODEL_CANDIDATES if m != cfg["model"]]]
    last_error: Exception | None = None
    raw = ""

    for model in models:
        for attempt in range(3):
            try:
                # Use native Ollama API for local models so think=false works.
                raw = _chat_completion(
                    cfg={**cfg, "model": model},
                    system=SYSTEM_PROMPT,
                    user=user,
                )
                if not (raw or "").strip():
                    raise ValueError(
                        "model returned empty content (thinking-only?). "
                        "Try another local model or disable thinking."
                    )
                data = _extract_json(raw)
                sql = str(data.get("sql", "")).strip()
                if not sql:
                    raise ValueError("JSON missing 'sql' field")
                return Proposal(
                    sql=sql,
                    tables_used=list(data.get("tables_used") or []),
                    rationale=str(data.get("rationale") or ""),
                    confidence=float(data.get("confidence") or 0.0),
                    raw=raw,
                    schema_cards_used=[c["name"] for c in linked],
                )
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:200]
                last_error = RuntimeError(f"{model}: HTTP {exc.code} — {body}")
                break
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < 3:
                    time.sleep(2**attempt)
                    continue
            except Exception as exc:
                snippet = (raw or "").strip().replace("\n", " ")[:180]
                last_error = ValueError(
                    f"{exc}" + (f" | raw: {snippet!r}" if snippet else "")
                )
                break

    return Proposal(
        sql="",
        tables_used=[],
        rationale="",
        confidence=0.0,
        raw=raw,
        schema_cards_used=[c["name"] for c in linked],
        error=str(last_error),
    )


def proposal_to_dict(p: Proposal) -> dict[str, Any]:
    d = asdict(p)
    return d
