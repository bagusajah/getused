"""Streamlit web app: upload PostgreSQL log files, get an issue-detection dashboard."""
from __future__ import annotations

import itertools

import altair as alt
import pandas as pd
import streamlit as st

from analysis import (
    DEFAULT_BRUTE_FORCE_THRESHOLD,
    DEFAULT_BRUTE_FORCE_WINDOW_MIN,
    DEFAULT_BUCKET_SECONDS,
    DEFAULT_SLOW_QUERY_LIMIT,
    DEFAULT_SLOW_QUERY_THRESHOLD_MS,
    DEFAULT_TOP_N,
    analyze,
)
from parser import DEFAULT_LOG_LINE_PREFIX, parse_log_stream
from report import generate_html_report

st.set_page_config(page_title="PostgreSQL Log Analyzer", layout="wide")

SEVERITY_COLORS = {
    "ERROR": "#d32f2f", "FATAL": "#7b1fa2", "PANIC": "#000000",
    "WARNING": "#f9a825", "LOG": "#1976d2", "NOTICE": "#388e3c", "INFO": "#0097a7",
}


def _severity_badge(severity: str) -> str:
    colors = {"high": "🔴", "medium": "🟠", "low": "⚪"}
    return colors.get(severity, "⚪")


st.title("🐘 PostgreSQL Log Analyzer")
st.caption("Upload stderr or csvlog PostgreSQL log files (.log, .csv, .gz) to get a searchable issue-detection dashboard.")

with st.sidebar:
    st.header("Settings")
    log_line_prefix = st.text_input(
        "log_line_prefix (stderr format only)",
        value=DEFAULT_LOG_LINE_PREFIX,
        help="Must match your postgresql.conf log_line_prefix setting. Ignored for csvlog files.",
    )
    bucket_choice = st.selectbox("Timeline bucket size", ["1 second", "1 minute", "5 minutes", "1 hour"], index=1)
    bucket_seconds = {"1 second": 1, "1 minute": 60, "5 minutes": 300, "1 hour": 3600}[bucket_choice]
    top_n = st.slider("Top N error patterns", 5, 50, DEFAULT_TOP_N)
    slow_query_limit = st.slider("Max slow queries to keep (top by duration)", 20, 1000, DEFAULT_SLOW_QUERY_LIMIT)
    slow_query_threshold_ms = st.number_input(
        "Slow query threshold (ms)", min_value=0.0, value=DEFAULT_SLOW_QUERY_THRESHOLD_MS, step=100.0
    )
    brute_force_threshold = st.slider("Brute-force: failed logins to flag", 2, 50, DEFAULT_BRUTE_FORCE_THRESHOLD)
    brute_force_window_min = st.slider("Brute-force: window (minutes)", 1, 120, DEFAULT_BRUTE_FORCE_WINDOW_MIN)

uploaded_files = st.file_uploader(
    "Upload PostgreSQL log file(s)",
    type=["log", "csv", "gz", "txt"],
    accept_multiple_files=True,
)

if not uploaded_files:
    st.info("Upload one or more log files to begin.")
    st.stop()


@st.cache_data(show_spinner="Parsing and analyzing log files…", max_entries=8)
def _run_analysis(file_bytes_list, filenames, log_line_prefix, bucket_seconds, top_n, slow_query_limit, slow_query_threshold_ms, brute_force_threshold, brute_force_window_min):
    import io as _io

    def all_entries():
        for data, name in zip(file_bytes_list, filenames):
            yield from parse_log_stream(_io.BytesIO(data), name, log_line_prefix=log_line_prefix)

    return analyze(
        all_entries(),
        bucket_seconds=bucket_seconds,
        top_n=top_n,
        slow_query_limit=slow_query_limit,
        slow_query_threshold_ms=slow_query_threshold_ms,
        brute_force_threshold=brute_force_threshold,
        brute_force_window_min=brute_force_window_min,
    )


file_bytes = [f.getvalue() for f in uploaded_files]
filenames = [f.name for f in uploaded_files]

result = _run_analysis(
    tuple(file_bytes), tuple(filenames), log_line_prefix, bucket_seconds, top_n,
    slow_query_limit, slow_query_threshold_ms, brute_force_threshold, brute_force_window_min,
)

if result.total_entries == 0:
    st.error("No entries could be parsed from the uploaded file(s). Check the log_line_prefix setting or file format.")
    st.stop()

# ---------------------------------------------------------------- Summary
st.header("1. Summary")
c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Total entries", f"{result.total_entries:,}")
c2.metric("Time range start", str(result.start_time) if result.start_time else "n/a")
c3.metric("Time range end", str(result.end_time) if result.end_time else "n/a")
c4.metric("Deadlocks", result.deadlock_count)
c5.metric("Slow queries (over threshold)", result.slow_query_count_over_threshold)

sev_df = pd.DataFrame(
    [{"severity": s, "count": c} for s, c in result.severity_counts.most_common()]
)
if not sev_df.empty:
    st.dataframe(sev_df, use_container_width=True, hide_index=True)

# ---------------------------------------------------------------- Timeline
st.header("2. Error timeline")
timeline_rows = result.timeline_rows()
if timeline_rows:
    tdf = pd.DataFrame(timeline_rows, columns=["bucket", "severity", "count"])
    chart = (
        alt.Chart(tdf)
        .mark_bar()
        .encode(
            x=alt.X("bucket:T", title="Time"),
            y=alt.Y("count:Q", title="Events", stack="zero"),
            color=alt.Color(
                "severity:N",
                scale=alt.Scale(domain=list(SEVERITY_COLORS.keys()), range=list(SEVERITY_COLORS.values())),
            ),
            tooltip=["bucket:T", "severity:N", "count:Q"],
        )
        .properties(height=320)
    )
    st.altair_chart(chart, use_container_width=True)
else:
    st.write("No timestamped entries available to chart.")

# ---------------------------------------------------------------- Top errors
st.header("3. Top error messages (normalized)")
if result.top_errors:
    edf = pd.DataFrame(
        [{"count": c, "normalized_message": p, "example": result.error_message_examples.get(p, "")} for p, c in result.top_errors]
    )
    st.dataframe(edf, use_container_width=True, hide_index=True)
else:
    st.write("No ERROR/FATAL/PANIC/WARNING messages found.")

# ---------------------------------------------------------------- Slow queries
st.header("4. Slow queries")
if result.slow_queries:
    sqdf = pd.DataFrame(
        [
            {
                "timestamp": sq.timestamp,
                "duration_ms": sq.duration_ms,
                "user": sq.user,
                "database": sq.database,
                "query": sq.query,
                "normalized_query": sq.normalized_query,
            }
            for sq in result.slow_queries
        ]
    )
    st.dataframe(sqdf, use_container_width=True, hide_index=True)
else:
    st.write('No "duration:" lines found — enable log_min_duration_statement to capture query timings.')

# ---------------------------------------------------------------- Deadlocks / lock waits
st.header("5. Deadlocks and lock waits")
col_a, col_b = st.columns(2)
with col_a:
    st.subheader(f"Deadlocks ({result.deadlock_count})")
    if result.deadlocks:
        ddf = pd.DataFrame([{"timestamp": d.timestamp, "message": d.message, "context": d.context} for d in result.deadlocks])
        st.dataframe(ddf, use_container_width=True, hide_index=True)
    else:
        st.write("No deadlocks detected.")
with col_b:
    st.subheader(f"Lock waits / timeouts ({result.lock_wait_count})")
    if result.lock_waits:
        lwdf = pd.DataFrame([{"timestamp": d.timestamp, "message": d.message, "context": d.context} for d in result.lock_waits])
        st.dataframe(lwdf, use_container_width=True, hide_index=True)
    else:
        st.write("No lock waits detected.")

# ---------------------------------------------------------------- Connections
st.header("6. Connection analysis")
col_c, col_d = st.columns(2)
with col_c:
    st.subheader("By user / database")
    if result.connections_by_user_db:
        cudf = pd.DataFrame(
            [{"user": u, "database": d, "connections": c} for (u, d), c in result.connections_by_user_db.most_common(50)]
        )
        st.dataframe(cudf, use_container_width=True, hide_index=True)
    else:
        st.write("No 'connection authorized' entries found.")
with col_d:
    st.subheader("By host")
    if result.connections_by_host:
        chdf = pd.DataFrame([{"host": h, "connections": c} for h, c in result.connections_by_host.most_common(50)])
        st.dataframe(chdf, use_container_width=True, hide_index=True)
    else:
        st.write("No host information found in connection log lines.")

st.subheader(f"Authentication failures (total: {result.auth_failure_count})")
if result.suspicious_hosts:
    st.warning(f"{len(result.suspicious_hosts)} host(s) show a possible brute-force pattern.")
    shdf = pd.DataFrame(
        [
            {
                "host": s.host,
                "failed_attempts": s.count,
                "users_targeted": ", ".join(sorted(s.users)),
                "first_seen": s.first_seen,
                "last_seen": s.last_seen,
            }
            for s in result.suspicious_hosts
        ]
    )
    st.dataframe(shdf, use_container_width=True, hide_index=True)
else:
    st.write("No brute-force pattern detected among authentication failures.")

# ---------------------------------------------------------------- Findings
st.header("7. Detected issues")
if result.findings:
    for f in result.findings:
        text = f"{_severity_badge(f.severity)} **[{f.severity.upper()}]** {f.text}"
        if f.severity == "high":
            st.error(text)
        elif f.severity == "medium":
            st.warning(text)
        else:
            st.info(text)
else:
    st.success("No notable issues detected.")

# ---------------------------------------------------------------- Export
st.header("Export")
html_report = generate_html_report(result)
st.download_button(
    label="📄 Export report as HTML",
    data=html_report,
    file_name="pg_log_report.html",
    mime="text/html",
)
