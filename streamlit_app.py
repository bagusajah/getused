"""Streamlit dashboard for pg_schema_analyzer.

Read-only PostgreSQL schema design review: connects with a read-only
session, introspects pg_catalog / pg_stat_* metadata, runs the same check
suite as the CLI, and renders the findings interactively. Table data is
never read.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import tempfile
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from pg_schema_analyzer.checks import run_checks
from pg_schema_analyzer.db import SchemaInspector
from pg_schema_analyzer.dsn import build_dsn
from pg_schema_analyzer.models import Severity, Table
from pg_schema_analyzer.report import render_html, render_json, summarize
from pg_schema_analyzer.scratch_db import EphemeralPostgres, ScratchDbError

st.set_page_config(
    page_title="pg_schema_analyzer",
    page_icon="🐘",
    layout="wide",
)

SEVERITY_COLOR = {
    Severity.CRITICAL: "#c0392b",
    Severity.WARNING: "#d68910",
    Severity.INFO: "#2471a3",
}
SEVERITY_LABEL = {s: s.value.upper() for s in Severity}


def _fmt_bytes(n: int) -> str:
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.0f} PiB"


def _connect(dsn: str) -> SchemaInspector:
    return SchemaInspector(dsn)


# ---------------------------------------------------------------- sidebar --

st.sidebar.title("🐘 pg_schema_analyzer")
st.sidebar.caption(
    "Read-only schema review. The connection is opened "
    "`READ ONLY` and no table data is ever queried — only "
    "`pg_catalog` / `pg_stat_*` metadata."
)

conn_mode = st.sidebar.radio(
    "Connect using", ["Connection fields", "Full DSN / URI", "Upload SQL dump"]
)

dsn_input = None
build_kwargs = None
upload_selected_db = None

if conn_mode == "Full DSN / URI":
    dsn_input = st.sidebar.text_input(
        "DSN", placeholder="postgresql://user:pass@host:5432/dbname"
    )

elif conn_mode == "Connection fields":
    host = st.sidebar.text_input("Host", value="localhost")
    port = st.sidebar.number_input("Port", min_value=1, max_value=65535, value=5432)
    dbname = st.sidebar.text_input("Database")
    user = st.sidebar.text_input("User")
    password = st.sidebar.text_input("Password", type="password")
    sslmode = st.sidebar.selectbox(
        "SSL mode", ["", "disable", "allow", "prefer", "require", "verify-ca", "verify-full"], index=0
    )
    build_kwargs = dict(
        host=host or None,
        port=port or None,
        dbname=dbname or None,
        user=user or None,
        password=password or None,
        sslmode=sslmode or None,
    )

else:  # Upload SQL dump
    st.sidebar.caption(
        "For a `pg_dump`/`pg_dumpall` **schema-only** file (plain SQL, not "
        "custom/tar format). It's loaded into a throwaway PostgreSQL "
        "instance reachable only over a private Unix socket — never on the "
        "network — then discarded when you replace the file, click Stop, "
        "or the server restarts."
    )
    uploaded = st.sidebar.file_uploader("Dump file (plain-text .sql)", type=["sql"])

    if uploaded is not None:
        file_hash = hashlib.sha256(uploaded.getvalue()).hexdigest()
        if st.session_state.get("scratch_file_hash") != file_hash:
            old = st.session_state.pop("scratch_pg", None)
            if old is not None:
                old.stop()
            for key in ("scratch_databases", "scratch_loaded", "scratch_load_is_error", "tables", "findings"):
                st.session_state.pop(key, None)
            st.session_state["scratch_file_hash"] = file_hash
            st.session_state["scratch_file_name"] = uploaded.name
            st.session_state["scratch_file_bytes"] = uploaded.getvalue()

    if st.sidebar.button(
        "📥 Load dump into scratch instance",
        use_container_width=True,
        disabled="scratch_file_bytes" not in st.session_state,
    ):
        with st.spinner("Starting scratch PostgreSQL instance and loading dump..."):
            try:
                old_pg = st.session_state.pop("scratch_pg", None)
                if old_pg is not None:
                    old_pg.stop()
                pg = EphemeralPostgres()
                pg.start()
                tmp_dir = Path(tempfile.mkdtemp(prefix="pgsa_upload_"))
                sql_path = tmp_dir / st.session_state["scratch_file_name"]
                sql_path.write_bytes(st.session_state["scratch_file_bytes"])
                ok, stderr_tail = pg.load_sql_file(sql_path)
                sql_path.unlink(missing_ok=True)
                tmp_dir.rmdir()
                st.session_state["scratch_pg"] = pg
                st.session_state["scratch_databases"] = pg.list_databases() if ok else []
                st.session_state["scratch_loaded"] = True
                if not ok:
                    st.session_state["scratch_load_is_error"] = True
                    st.session_state["scratch_load_summary"] = (
                        f"psql could not run the dump: {stderr_tail[-500:] or 'unknown error'}"
                    )
                else:
                    st.session_state["scratch_load_is_error"] = False
                    error_count = stderr_tail.count("ERROR:")
                    st.session_state["scratch_load_summary"] = (
                        f"Loaded with {error_count} statement error(s) reported by psql "
                        f"(common causes: server-version-specific SET options, or objects "
                        f"that already exist — usually harmless for schema analysis)."
                        if error_count
                        else "Loaded cleanly."
                    )
            except ScratchDbError as exc:
                st.sidebar.error(str(exc))

    if st.session_state.get("scratch_loaded"):
        if st.session_state.get("scratch_load_is_error"):
            st.sidebar.error(st.session_state["scratch_load_summary"])
        else:
            st.sidebar.success(st.session_state["scratch_load_summary"])
        dbs = st.session_state.get("scratch_databases", [])
        if dbs:
            upload_selected_db = st.sidebar.selectbox("Database", dbs)
        elif not st.session_state.get("scratch_load_is_error"):
            st.sidebar.warning("No user databases were found in the dump.")
        if st.sidebar.button("⏹️ Stop scratch instance", use_container_width=True):
            pg = st.session_state.pop("scratch_pg", None)
            if pg is not None:
                pg.stop()
            for key in ("scratch_databases", "scratch_loaded", "scratch_load_is_error", "scratch_file_hash", "scratch_file_bytes", "tables", "findings"):
                st.session_state.pop(key, None)
            st.rerun()

st.sidebar.caption(
    "Credentials and uploaded files are held only in this browser "
    "session's memory / a throwaway temp instance — never written to "
    "persistent storage or logged."
)

st.sidebar.divider()


def _current_dsn() -> str | None:
    """The DSN to introspect, based on the selected connection mode."""
    if conn_mode == "Full DSN / URI":
        return dsn_input
    if conn_mode == "Connection fields":
        return build_dsn(**build_kwargs)
    # Upload SQL dump
    pg: EphemeralPostgres | None = st.session_state.get("scratch_pg")
    if pg is None or not upload_selected_db:
        return None
    return pg.dsn(upload_selected_db)


ready_for_schema_discovery = conn_mode != "Upload SQL dump" or st.session_state.get("scratch_loaded")

if ready_for_schema_discovery:
    if st.sidebar.button("🔎 Discover schemas", use_container_width=True):
        dsn = _current_dsn()
        if not dsn:
            st.sidebar.error("Nothing to connect to yet.")
        else:
            try:
                with _connect(dsn) as inspector:
                    st.session_state["available_schemas"] = inspector.list_schemas()
                st.sidebar.success(f"Found {len(st.session_state['available_schemas'])} schema(s).")
            except Exception as exc:  # noqa: BLE001
                st.sidebar.error(f"Could not connect: {exc}")

available_schemas = st.session_state.get("available_schemas", [])
if available_schemas:
    schema = st.sidebar.selectbox("Schema", available_schemas, index=available_schemas.index("public") if "public" in available_schemas else 0)
else:
    schema = st.sidebar.text_input("Schema", value="public")

exclude_raw = st.sidebar.text_input("Exclude tables (comma-separated)", value="")
exclude_tables = {t.strip() for t in exclude_raw.split(",") if t.strip()}

min_severity = st.sidebar.select_slider(
    "Minimum severity to display", options=["info", "warning", "critical"], value="info"
)

run_clicked = st.sidebar.button(
    "▶️ Run analysis", type="primary", use_container_width=True, disabled=not ready_for_schema_discovery
)

if st.sidebar.button("Clear results", use_container_width=True):
    for key in ("tables", "findings", "analyzed_schema", "analyzed_at"):
        st.session_state.pop(key, None)
    st.rerun()

# ------------------------------------------------------------ run analysis --

if run_clicked:
    dsn = _current_dsn()
    if not dsn:
        st.error("Nothing to connect to yet.")
        st.stop()
    with st.spinner(f"Introspecting schema '{schema}'..."):
        try:
            with _connect(dsn) as inspector:
                if not inspector.schema_exists(schema):
                    st.error(f"Schema '{schema}' does not exist.")
                    st.stop()
                tables = inspector.load_schema(schema, exclude=exclude_tables)
        except Exception as exc:  # noqa: BLE001
            st.error(f"Could not connect or introspect: {exc}")
            st.stop()

    if not tables:
        st.warning(f"Schema '{schema}' has no tables (after exclusions).")
        st.stop()

    st.session_state["tables"] = tables
    st.session_state["findings"] = run_checks(tables)
    st.session_state["analyzed_schema"] = schema
    st.session_state["analyzed_at"] = dt.datetime.now()

# ------------------------------------------------------------------ main --

tables: list[Table] | None = st.session_state.get("tables")
findings = st.session_state.get("findings")

if tables is None:
    st.title("pg_schema_analyzer")
    st.markdown(
        "Connect to a PostgreSQL database in the sidebar and click "
        "**Run analysis** to review a schema for common design problems: "
        "missing primary keys, foreign keys without a covering index, "
        "duplicate/redundant/unused indexes, `timestamp` vs `timestamptz`, "
        "naming issues, table bloat, circular FK dependencies, and more."
    )
    st.info("No analysis has been run yet.")
    st.stop()

min_rank = Severity(min_severity).rank
visible_findings = [f for f in findings if f.severity.rank <= min_rank]
summary = summarize(tables, findings)

st.title(f"Schema report: `{st.session_state['analyzed_schema']}`")
st.caption(f"Generated {st.session_state['analyzed_at']:%Y-%m-%d %H:%M:%S}")

cols = st.columns(6)
cols[0].metric("Tables", summary["tables"])
cols[1].metric("Rows (est.)", f"{summary['total_rows_estimate']:,}")
cols[2].metric("Total size", _fmt_bytes(summary["total_size_bytes"]))
cols[3].metric("Critical", summary["findings_critical"])
cols[4].metric("Warning", summary["findings_warning"])
cols[5].metric("Info", summary["findings_info"])

tab_findings, tab_tables, tab_export = st.tabs(["Findings", "Tables", "Export"])

# --- Findings tab -----------------------------------------------------

with tab_findings:
    if not findings:
        st.success("No issues found by the configured checks.")
    else:
        cat_counts: dict[tuple[str, Severity], int] = {}
        for f in findings:
            key = (f.category, f.severity)
            cat_counts[key] = cat_counts.get(key, 0) + 1
        chart_df = pd.DataFrame(
            [
                {"category": cat, "severity": SEVERITY_LABEL[sev], "count": n}
                for (cat, sev), n in cat_counts.items()
            ]
        )
        chart = (
            alt.Chart(chart_df)
            .mark_bar()
            .encode(
                x=alt.X("count:Q", title="Findings"),
                y=alt.Y("category:N", sort="-x", title=None),
                color=alt.Color(
                    "severity:N",
                    title="Severity",
                    scale=alt.Scale(
                        domain=["CRITICAL", "WARNING", "INFO"],
                        range=[SEVERITY_COLOR[Severity.CRITICAL], SEVERITY_COLOR[Severity.WARNING], SEVERITY_COLOR[Severity.INFO]],
                    ),
                ),
                tooltip=["category", "severity", "count"],
            )
            .properties(height=max(120, 24 * chart_df["category"].nunique()))
        )
        st.altair_chart(chart, use_container_width=True)

        all_categories = sorted({f.category for f in findings})
        all_tables = sorted({f.table for f in findings if f.table})
        f_col1, f_col2, f_col3 = st.columns([1, 1, 2])
        with f_col1:
            sev_filter = st.multiselect(
                "Severity", ["critical", "warning", "info"], default=["critical", "warning", "info"]
            )
        with f_col2:
            table_filter = st.multiselect("Table", all_tables)
        with f_col3:
            cat_filter = st.multiselect("Category", all_categories)

        rows = [
            f
            for f in visible_findings
            if f.severity.value in sev_filter
            and (not table_filter or f.table in table_filter)
            and (not cat_filter or f.category in cat_filter)
        ]
        df = pd.DataFrame(
            [
                {
                    "Severity": SEVERITY_LABEL[f.severity],
                    "Table": f.table or "(schema-wide)",
                    "Category": f.category,
                    "Message": f.message,
                    "Detail": f.detail,
                }
                for f in rows
            ]
        )
        st.dataframe(
            df,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Severity": st.column_config.TextColumn(width="small"),
                "Table": st.column_config.TextColumn(width="medium"),
                "Category": st.column_config.TextColumn(width="medium"),
                "Message": st.column_config.TextColumn(width="large"),
                "Detail": st.column_config.TextColumn(width="large"),
            },
        )
        st.caption(f"{len(rows)} of {len(visible_findings)} findings shown (severity ≥ {min_severity}).")

# --- Tables tab ---------------------------------------------------------

with tab_tables:
    table_names = [t.qualified_name for t in tables]
    selected = st.selectbox("Table", table_names)
    t = next(x for x in tables if x.qualified_name == selected)

    info_cols = st.columns(4)
    info_cols[0].metric("Rows (est.)", f"{t.stats.live_rows:,}" if t.stats else "n/a")
    info_cols[1].metric("Size", _fmt_bytes(t.stats.total_size_bytes) if t.stats else "n/a")
    dead_ratio = (
        t.stats.dead_rows / (t.stats.live_rows + t.stats.dead_rows)
        if t.stats and (t.stats.live_rows + t.stats.dead_rows) > 0
        else 0
    )
    info_cols[2].metric("Dead tuple ratio", f"{dead_ratio:.1%}" if t.stats else "n/a")
    info_cols[3].metric("Indexes", len(t.indexes))

    st.markdown("**Columns**")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Column": c.name,
                    "Type": c.data_type,
                    "Not null": c.not_null,
                    "Default": c.default or "",
                    "Identity": c.identity,
                    "In PK": c.name in t.primary_key,
                }
                for c in t.columns
            ]
        ),
        use_container_width=True,
        hide_index=True,
    )

    col_a, col_b = st.columns(2)
    with col_a:
        st.markdown("**Foreign keys**")
        if t.foreign_keys:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Name": fk.name,
                            "Columns": ", ".join(fk.columns),
                            "References": fk.ref_table,
                            "Ref. columns": ", ".join(fk.ref_columns),
                            "On delete": fk.on_delete,
                        }
                        for fk in t.foreign_keys
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.caption("None")

        st.markdown("**Constraints**")
        if t.constraints:
            st.dataframe(
                pd.DataFrame(
                    [{"Name": c.name, "Kind": c.kind, "Definition": c.definition} for c in t.constraints]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.caption("None")

    with col_b:
        st.markdown("**Indexes**")
        if t.indexes:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Name": idx.name,
                            "Columns": ", ".join(idx.columns),
                            "Unique": idx.is_unique,
                            "Primary": idx.is_primary,
                            "Valid": idx.is_valid,
                            "Scans": idx.scans if idx.scans is not None else "n/a",
                            "Size": _fmt_bytes(idx.size_bytes),
                        }
                        for idx in t.indexes
                    ]
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.caption("None")

    table_findings = [f for f in findings if f.table == t.qualified_name]
    if table_findings:
        st.markdown("**Findings for this table**")
        for f in sorted(table_findings, key=lambda f: f.severity.rank):
            color = SEVERITY_COLOR[f.severity]
            st.markdown(
                f'<span style="background:{color};color:#fff;padding:1px 6px;'
                f'border-radius:4px;font-size:0.75rem;font-weight:600">'
                f"{SEVERITY_LABEL[f.severity]}</span> "
                f"**{f.category}**: {f.message}"
                + (f"<br><span style='color:#888;font-size:0.85rem'>{f.detail}</span>" if f.detail else ""),
                unsafe_allow_html=True,
            )

# --- Export tab -----------------------------------------------------------

with tab_export:
    st.markdown("Download the full report (all findings, ignoring the sidebar's severity filter).")
    schema_name = st.session_state["analyzed_schema"]
    ts = st.session_state["analyzed_at"].strftime("%Y%m%d_%H%M%S")

    json_bytes = render_json(tables, findings).encode("utf-8")
    html_bytes = render_html(tables, findings).encode("utf-8")
    csv_bytes = pd.DataFrame([f.as_dict() for f in findings]).to_csv(index=False).encode("utf-8")

    d1, d2, d3 = st.columns(3)
    d1.download_button(
        "⬇️ JSON", json_bytes, file_name=f"pg_schema_report_{schema_name}_{ts}.json", mime="application/json", use_container_width=True
    )
    d2.download_button(
        "⬇️ HTML", html_bytes, file_name=f"pg_schema_report_{schema_name}_{ts}.html", mime="text/html", use_container_width=True
    )
    d3.download_button(
        "⬇️ CSV (findings)", csv_bytes, file_name=f"pg_schema_findings_{schema_name}_{ts}.csv", mime="text/csv", use_container_width=True
    )
