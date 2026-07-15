"""Cloakbox SQL Boatman — dual-pane Streamlit UI.

Chat pane: natural language → proposed SQL → approve/run.
Results pane: dataframe only (never fed back into the LLM context).

Research pattern: Vanna dual-output + OWASP human-in-the-loop + DIN-SQL schema cards.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "pipeline"))

from boatman_sql import (  # noqa: E402
    CLOAKBOX_PATH,
    OLLAMA_DEFAULT_MODEL,
    execute_readonly,
    list_ollama_models,
    llm_config,
    propose_sql,
    schema_feedback_for_tables,
)

st.set_page_config(
    page_title="Cloakbox SQL Boatman",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
<style>
  .block-container { padding-top: 1rem; padding-bottom: 2.5rem; max-width: 1400px; }
  h1, h2, h3 {
    letter-spacing: -0.02em;
  }
  [data-testid="stMarkdownContainer"] h2 {
    font-size: 1.2rem !important;
    font-weight: 700;
    margin-bottom: 0.15rem !important;
  }
  [data-testid="stMarkdownContainer"] h3 {
    font-size: 1rem !important;
    font-weight: 600;
    margin-top: 0.75rem !important;
  }
  [data-testid="stCaptionContainer"] { opacity: 0.82; }
  [data-testid="stCode"] { font-size: 0.82rem; }
  div[data-testid="stChatMessage"] { padding: 0.5rem 0.65rem; }
  .boatman-metric-row {
    display: flex; flex-wrap: wrap; gap: 0.45rem; margin: 0.25rem 0 0.65rem;
  }
  .boatman-pill {
    display: inline-block; font-size: 0.78rem; padding: 0.18rem 0.55rem;
    border-radius: 999px; border: 1px solid rgba(128,128,128,0.28);
    background: rgba(128,128,128,0.08);
  }
  .boatman-empty {
    padding: 2.75rem 1.25rem; text-align: center; opacity: 0.8;
    border: 1px dashed rgba(128,128,128,0.35); border-radius: 12px;
    margin-top: 0.5rem;
  }
  .boatman-empty strong { display: block; font-size: 1rem; margin-bottom: 0.35rem; }
  div[data-testid="stButton"] > button[kind="secondary"] {
    border-radius: 999px; font-size: 0.78rem;
    white-space: normal; height: auto; min-height: 2.25rem;
    padding-top: 0.35rem; padding-bottom: 0.35rem;
  }
</style>
""",
    unsafe_allow_html=True,
)

EXAMPLE_QUESTIONS = [
    "How many students are at each campus?",
    "average assessment score by subject",
    "how many students at west campus passed an assessment",
    "List teachers by department.",
]


def _init_state() -> None:
    defaults = {
        "messages": [],
        "pending_sql": "",
        "pending_rationale": "",
        "pending_confidence": None,
        "last_status": None,
        "result_df": None,
        "result_sql": "",
        "result_elapsed_ms": None,
        "schema_used": [],
        "seed_question": None,
        "sql_editor": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def _clear_session() -> None:
    st.session_state.messages = []
    st.session_state.pending_sql = ""
    st.session_state.pending_rationale = ""
    st.session_state.pending_confidence = None
    st.session_state.last_status = None
    st.session_state.result_df = None
    st.session_state.result_sql = ""
    st.session_state.result_elapsed_ms = None
    st.session_state.schema_used = []
    st.session_state.seed_question = None
    # Defer wiping the widget key — Clear is clicked after widgets exist.
    st.session_state._sql_editor_next = ""


def _set_pending_sql(
    sql: str, *, rationale: str = "", confidence: float | None = None
) -> None:
    """Queue SQL into the editor.

    Streamlit forbids writing ``session_state.sql_editor`` after the
    ``text_area(key="sql_editor")`` widget is created in the same run.
    We stash the value and apply it at the top of the *next* run (see
    ``_sync_sql_editor``), before the widget is instantiated.
    """
    st.session_state.pending_sql = sql
    st.session_state._sql_editor_next = sql
    if rationale:
        st.session_state.pending_rationale = rationale
    if confidence is not None:
        st.session_state.pending_confidence = confidence


def _sync_sql_editor() -> None:
    """Apply a deferred SQL editor update before the widget exists."""
    if "_sql_editor_next" in st.session_state:
        st.session_state.sql_editor = st.session_state.pop("_sql_editor_next")


def _append_chat(role: str, content: str) -> None:
    """Append text-only chat turns (no dataframes / cell values)."""
    st.session_state.messages.append({"role": role, "content": content})


def _run_propose(question: str, *, include_raw: bool, repair: dict | None = None) -> None:
    with st.spinner("Drafting SQL…"):
        proposal = propose_sql(question, include_raw=include_raw, repair=repair)
    if proposal.error:
        text = f"Could not propose SQL: `{proposal.error}`"
        _append_chat("assistant", text)
        return
    _set_pending_sql(
        proposal.sql,
        rationale=proposal.rationale,
        confidence=proposal.confidence,
    )
    st.session_state.schema_used = proposal.schema_cards_used
    conf = f"{proposal.confidence:.0%}" if proposal.confidence is not None else "—"
    tables = ", ".join(proposal.schema_cards_used) or "—"
    text = (
        f"{proposal.rationale or 'Proposed a query.'}\n\n"
        f"Confidence **{conf}** · Tables: `{tables}`\n\n"
        f"```sql\n{proposal.sql}\n```"
    )
    _append_chat("assistant", text)


def _run_query(sql: str) -> None:
    sql = sql.strip()
    if not sql:
        return
    _set_pending_sql(sql)
    with st.spinner("Running read-only query…"):
        result = execute_readonly(sql)
    st.session_state.last_status = result.status_for_llm()
    st.session_state.result_sql = result.sql
    st.session_state.result_elapsed_ms = result.elapsed_ms
    if result.ok:
        st.session_state.result_df = result.dataframe
        _append_chat(
            "assistant",
            f"**{result.row_count:,}** rows · "
            f"`{', '.join(result.columns)}` · "
            f"{result.elapsed_ms:.0f} ms — see Results.",
        )
    else:
        st.session_state.result_df = None
        _append_chat("assistant", f"Query failed: `{result.error}`")


_init_state()
_sync_sql_editor()

with st.sidebar:
    st.markdown("### Cloakbox Boatman")
    st.caption("Ask → review SQL → run. Results stay on the right.")

    db_ok = CLOAKBOX_PATH.exists()
    st.markdown(
        f"<span class='boatman-pill'>{'DB ready' if db_ok else 'DB missing'}</span> "
        f"`{CLOAKBOX_PATH.name}`",
        unsafe_allow_html=True,
    )

    cfg = llm_config()
    local_models = list_ollama_models()
    if cfg.get("backend") == "ollama" and local_models:
        default_idx = (
            local_models.index(cfg["model"]) if cfg["model"] in local_models else 0
        )
        chosen = st.selectbox(
            "Model",
            local_models,
            index=default_idx,
            help="Local Ollama models already pulled on this Mac.",
        )
        os.environ["OLLAMA_MODEL"] = chosen
        os.environ["BOATMAN_BACKEND"] = "ollama"
        st.caption(f"Default: `{OLLAMA_DEFAULT_MODEL}`")
    else:
        st.caption(f"LLM: `{cfg.get('model', '?')}` ({cfg.get('backend', '?')})")
        if cfg.get("backend") == "ollama":
            st.warning("Ollama listed no models. Try `ollama list`.")

    include_raw = st.toggle("Include raw_* tables", value=False)

    st.divider()
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Clear", use_container_width=True, help="Reset chat, SQL, and results"):
            _clear_session()
            st.rerun()
    with c2:
        can_fix = bool(
            st.session_state.last_status and not st.session_state.last_status.get("ok")
        )
        if st.button(
            "Fix SQL",
            use_container_width=True,
            disabled=not can_fix,
            help="Re-ask using error status + schema only (no result cells).",
        ):
            question = "Fix the previous SQL based on the error feedback."
            _append_chat("user", question)
            repair = {
                "previous_sql": st.session_state.pending_sql or st.session_state.result_sql,
                "status": st.session_state.last_status,
                "schema": schema_feedback_for_tables(st.session_state.schema_used),
            }
            _run_propose(question, include_raw=include_raw, repair=repair)
            st.rerun()

    st.divider()
    st.caption(
        "FERPA: opens `cloakbox.duckdb` read-only. "
        "Tokens (`SUB_…`, `TCH_…`) stay opaque. Never decode."
    )

left, right = st.columns([1.05, 0.95], gap="medium")

with left:
    st.markdown("## Ask")
    st.caption("The model drafts SQL. You approve before anything runs.")

    if not st.session_state.messages and not st.session_state.pending_sql:
        st.markdown("**Try one**")
        cols = st.columns(2)
        for i, example in enumerate(EXAMPLE_QUESTIONS):
            with cols[i % 2]:
                if st.button(example, key=f"ex_{i}", use_container_width=True):
                    st.session_state.seed_question = example
                    st.rerun()

    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    # Always render chat_input (Streamlit requirement); seed overrides when set.
    typed = st.chat_input("Ask a data question…")
    prompt = st.session_state.seed_question or typed
    if st.session_state.seed_question:
        st.session_state.seed_question = None

    if prompt:
        _append_chat("user", prompt)
        repair = None
        if st.session_state.last_status and not st.session_state.last_status.get("ok"):
            repair = {
                "previous_sql": st.session_state.pending_sql or st.session_state.result_sql,
                "status": st.session_state.last_status,
                "schema": schema_feedback_for_tables(st.session_state.schema_used),
            }
        _run_propose(prompt, include_raw=include_raw, repair=repair)
        st.rerun()

    st.markdown("### Proposed SQL")
    if st.session_state.pending_rationale:
        conf = st.session_state.pending_confidence
        conf_txt = f" · {conf:.0%} confidence" if conf is not None else ""
        st.caption(f"{st.session_state.pending_rationale}{conf_txt}")

    edited = st.text_area(
        "SQL (editable)",
        height=160,
        label_visibility="collapsed",
        key="sql_editor",
        placeholder="SELECT …\n\nAsk a question above, or paste SQL here.",
    )

    run_col, save_col = st.columns([2, 1])
    with run_col:
        run_clicked = st.button(
            "Run query",
            type="primary",
            use_container_width=True,
            disabled=not (edited or "").strip(),
        )
    with save_col:
        st.download_button(
            "Save .sql",
            data=(edited or "").encode("utf-8"),
            file_name="boatman_query.sql",
            mime="text/plain",
            use_container_width=True,
            disabled=not (edited or "").strip(),
        )

    if run_clicked:
        _run_query(edited or "")
        st.rerun()

    if st.session_state.last_status:
        ok = st.session_state.last_status.get("ok")
        label = (
            "Last run status"
            if ok
            else "Error status — use Fix SQL in the sidebar"
        )
        with st.expander(label, expanded=not ok):
            st.json(st.session_state.last_status)
            st.caption("This is what the model may see on repair — never result cells.")

with right:
    st.markdown("## Results")
    st.caption("For you only — cells never go back to the model.")

    df = st.session_state.result_df
    if df is not None:
        n_rows, n_cols = df.shape
        elapsed = st.session_state.result_elapsed_ms
        elapsed_txt = f"{elapsed:.0f} ms" if elapsed is not None else "—"
        st.markdown(
            f"<div class='boatman-metric-row'>"
            f"<span class='boatman-pill'><strong>{n_rows:,}</strong> rows</span>"
            f"<span class='boatman-pill'><strong>{n_cols}</strong> columns</span>"
            f"<span class='boatman-pill'>{elapsed_txt}</span>"
            f"</div>",
            unsafe_allow_html=True,
        )

        with st.expander("SQL that produced these rows", expanded=False):
            st.code(st.session_state.result_sql, language="sql")

        st.dataframe(df, use_container_width=True, hide_index=True, height=440)

        st.download_button(
            "Download CSV",
            data=df.to_csv(index=False).encode("utf-8"),
            file_name="boatman_results.csv",
            mime="text/csv",
            use_container_width=True,
        )
    else:
        st.markdown(
            """
            <div class="boatman-empty">
              <strong>No results yet</strong>
              Ask on the left, review the SQL, then hit Run query.
              Rows land here — never in the chat the model sees.
            </div>
            """,
            unsafe_allow_html=True,
        )
