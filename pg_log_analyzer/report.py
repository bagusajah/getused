"""Render an AnalysisResult as a standalone HTML report."""
from __future__ import annotations

import html
from datetime import datetime

from analysis import AnalysisResult

_CSS = """
body { font-family: -apple-system, Segoe UI, Roboto, sans-serif; margin: 2rem; color: #1a1a1a; background: #fff; }
h1, h2 { border-bottom: 2px solid #eee; padding-bottom: 0.3rem; }
table { border-collapse: collapse; width: 100%; margin-bottom: 1.5rem; font-size: 0.9rem; }
th, td { border: 1px solid #ddd; padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: #f5f5f5; }
tr:nth-child(even) { background: #fafafa; }
.finding-high { color: #b00020; font-weight: 600; }
.finding-medium { color: #b06a00; font-weight: 600; }
.finding-low { color: #555; }
.badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 0.8rem; color: #fff; }
.badge-high { background: #b00020; }
.badge-medium { background: #b06a00; }
.badge-low { background: #607d8b; }
code { background: #f2f2f2; padding: 1px 4px; border-radius: 3px; }
.summary-grid { display: flex; gap: 2rem; flex-wrap: wrap; margin-bottom: 1rem; }
.summary-item { background: #f5f5f5; padding: 0.8rem 1.2rem; border-radius: 6px; }
.summary-item .value { font-size: 1.4rem; font-weight: 700; display: block; }
"""


def _esc(value) -> str:
    return html.escape("" if value is None else str(value))


def _severity_table(counts) -> str:
    rows = "".join(
        f"<tr><td>{_esc(sev)}</td><td>{_esc(count)}</td></tr>"
        for sev, count in sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
    )
    return f"<table><tr><th>Severity</th><th>Count</th></tr>{rows}</table>"


def _findings_html(findings) -> str:
    if not findings:
        return "<p>No notable issues detected.</p>"
    items = "".join(
        f'<li class="finding-{f.severity}"><span class="badge badge-{f.severity}">{f.severity.upper()}</span> {_esc(f.text)}</li>'
        for f in findings
    )
    return f"<ul>{items}</ul>"


def _top_errors_html(top_errors) -> str:
    if not top_errors:
        return "<p>No errors, fatals, or warnings found.</p>"
    rows = "".join(
        f"<tr><td>{_esc(count)}</td><td><code>{_esc(pattern)}</code></td></tr>"
        for pattern, count in top_errors
    )
    return f"<table><tr><th>Count</th><th>Normalized message</th></tr>{rows}</table>"


def _slow_queries_html(slow_queries) -> str:
    if not slow_queries:
        return "<p>No slow queries recorded (no lines with a duration:).</p>"
    rows = "".join(
        f"<tr><td>{_esc(sq.timestamp)}</td><td>{sq.duration_ms:.1f} ms</td>"
        f"<td>{_esc(sq.user)}</td><td>{_esc(sq.database)}</td><td><code>{_esc(sq.query)}</code></td></tr>"
        for sq in slow_queries
    )
    return f"<table><tr><th>Timestamp</th><th>Duration</th><th>User</th><th>DB</th><th>Query</th></tr>{rows}</table>"


def _events_html(events, empty_message) -> str:
    if not events:
        return f"<p>{empty_message}</p>"
    rows = "".join(
        f"<tr><td>{_esc(e.timestamp)}</td><td>{_esc(e.message)}</td><td>{_esc(e.context)}</td></tr>"
        for e in events
    )
    return f"<table><tr><th>Timestamp</th><th>Message</th><th>Context/Query</th></tr>{rows}</table>"


_SEVERITY_COLORS = {
    "ERROR": "#d32f2f", "FATAL": "#7b1fa2", "PANIC": "#000000",
    "WARNING": "#f9a825", "LOG": "#1976d2", "NOTICE": "#388e3c", "INFO": "#0097a7",
}


def _timeline_svg(result: AnalysisResult, width: int = 900, height: int = 260) -> str:
    rows = result.timeline_rows()
    if not rows:
        return "<p>No timestamped entries to chart.</p>"

    buckets = sorted({r[0] for r in rows})
    bucket_index = {b: i for i, b in enumerate(buckets)}
    severities = sorted({r[1] for r in rows})
    totals_per_bucket = [0] * len(buckets)
    stacks = {sev: [0] * len(buckets) for sev in severities}
    for bucket, severity, count in rows:
        idx = bucket_index[bucket]
        stacks[severity][idx] = count
        totals_per_bucket[idx] += count

    max_total = max(totals_per_bucket) or 1
    plot_h = height - 40
    bar_w = max(width / len(buckets) - 2, 1)

    bars = []
    for i, bucket in enumerate(buckets):
        y_offset = 0
        x = i * (width / len(buckets))
        for sev in severities:
            count = stacks[sev][i]
            if not count:
                continue
            bar_h = (count / max_total) * plot_h
            y = plot_h - y_offset - bar_h
            color = _SEVERITY_COLORS.get(sev, "#999")
            bars.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" fill="{color}">'
                f"<title>{_esc(bucket)} {_esc(sev)}: {count}</title></rect>"
            )
            y_offset += bar_h

    legend = "".join(
        f'<span class="badge" style="background:{_SEVERITY_COLORS.get(sev, "#999")}">{_esc(sev)}</span>'
        for sev in severities
    )
    svg = (
        f'<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}" xmlns="http://www.w3.org/2000/svg">'
        + "".join(bars)
        + "</svg>"
    )
    return f"<p>{legend}</p>{svg}"


def _connections_html(result: AnalysisResult) -> str:
    by_user_db = "".join(
        f"<tr><td>{_esc(u)}</td><td>{_esc(d)}</td><td>{_esc(c)}</td></tr>"
        for (u, d), c in result.connections_by_user_db.most_common(50)
    )
    by_host = "".join(
        f"<tr><td>{_esc(h)}</td><td>{_esc(c)}</td></tr>"
        for h, c in result.connections_by_host.most_common(50)
    )
    suspicious = "".join(
        f"<tr><td>{_esc(s.host)}</td><td>{_esc(s.count)}</td><td>{_esc(', '.join(sorted(s.users)))}</td>"
        f"<td>{_esc(s.first_seen)}</td><td>{_esc(s.last_seen)}</td></tr>"
        for s in result.suspicious_hosts
    )
    suspicious_block = (
        f"<h3>Suspicious hosts (possible brute-force)</h3>"
        f"<table><tr><th>Host</th><th>Failures</th><th>Users targeted</th><th>First seen</th><th>Last seen</th></tr>{suspicious}</table>"
        if result.suspicious_hosts else "<p>No brute-force pattern detected.</p>"
    )
    return f"""
    <h3>Connections by user / database</h3>
    <table><tr><th>User</th><th>Database</th><th>Connections</th></tr>{by_user_db}</table>
    <h3>Connections by host</h3>
    <table><tr><th>Host</th><th>Connections</th></tr>{by_host}</table>
    {suspicious_block}
    <p><strong>Total authentication failures:</strong> {_esc(result.auth_failure_count)}</p>
    """


def generate_html_report(result: AnalysisResult, title: str = "PostgreSQL Log Analysis Report") -> str:
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    summary = f"""
    <div class="summary-grid">
      <div class="summary-item"><span class="value">{_esc(result.total_entries)}</span>Total entries</div>
      <div class="summary-item"><span class="value">{_esc(result.start_time)}</span>Start</div>
      <div class="summary-item"><span class="value">{_esc(result.end_time)}</span>End</div>
      <div class="summary-item"><span class="value">{_esc(result.deadlock_count)}</span>Deadlocks</div>
      <div class="summary-item"><span class="value">{_esc(len(result.slow_queries))}</span>Slow queries captured</div>
    </div>
    """

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>{_esc(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<h1>{_esc(title)}</h1>
<p>Generated {_esc(generated_at)}</p>

<h2>1. Summary</h2>
{summary}
{_severity_table(result.severity_counts)}

<h2>2. Error timeline</h2>
{_timeline_svg(result)}

<h2>3. Top error messages (normalized)</h2>
{_top_errors_html(result.top_errors)}

<h2>4. Slow queries</h2>
{_slow_queries_html(result.slow_queries)}

<h2>5. Deadlocks and lock waits</h2>
<h3>Deadlocks ({_esc(result.deadlock_count)})</h3>
{_events_html(result.deadlocks, "No deadlocks detected.")}
<h3>Lock waits / lock timeouts ({_esc(result.lock_wait_count)})</h3>
{_events_html(result.lock_waits, "No lock waits detected.")}

<h2>6. Connection analysis</h2>
{_connections_html(result)}

<h2>7. Detected issues</h2>
{_findings_html(result.findings)}

</body>
</html>
"""
