"""Render findings + schema summary as text, JSON, or a standalone HTML page."""

from __future__ import annotations

import html
import json
from collections import Counter

from .models import Finding, Severity, Table

_SEVERITY_LABEL = {
    Severity.CRITICAL: "CRITICAL",
    Severity.WARNING: "WARNING",
    Severity.INFO: "INFO",
}

_ANSI = {
    Severity.CRITICAL: "\033[91m",
    Severity.WARNING: "\033[93m",
    Severity.INFO: "\033[96m",
}
_RESET = "\033[0m"
_BOLD = "\033[1m"


def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.0f} PiB"


def summarize(tables: list[Table], findings: list[Finding]) -> dict:
    counts = Counter(f.severity for f in findings)
    total_size = sum(t.stats.total_size_bytes for t in tables if t.stats)
    total_rows = sum(t.stats.live_rows for t in tables if t.stats)
    return {
        "tables": len(tables),
        "total_rows_estimate": total_rows,
        "total_size_bytes": total_size,
        "findings_critical": counts.get(Severity.CRITICAL, 0),
        "findings_warning": counts.get(Severity.WARNING, 0),
        "findings_info": counts.get(Severity.INFO, 0),
    }


def render_text(tables: list[Table], findings: list[Finding], color: bool = True) -> str:
    lines = []
    summary = summarize(tables, findings)

    def c(sev: Severity, s: str) -> str:
        if not color:
            return s
        return f"{_ANSI[sev]}{s}{_RESET}"

    def b(s: str) -> str:
        return f"{_BOLD}{s}{_RESET}" if color else s

    lines.append(b("=== pg_schema_analyzer report ==="))
    lines.append(
        f"tables: {summary['tables']}  "
        f"rows (est.): {summary['total_rows_estimate']:,}  "
        f"size: {_fmt_bytes(summary['total_size_bytes'])}"
    )
    lines.append(
        f"findings: "
        f"{c(Severity.CRITICAL, str(summary['findings_critical']) + ' critical')}, "
        f"{c(Severity.WARNING, str(summary['findings_warning']) + ' warning')}, "
        f"{c(Severity.INFO, str(summary['findings_info']) + ' info')}"
    )
    lines.append("")

    if not findings:
        lines.append("No issues found by the configured checks.")
        return "\n".join(lines)

    current_table = object()
    for f in findings:
        key = f.table or "(schema-wide)"
        if key != current_table:
            lines.append(b(f"-- {key}"))
            current_table = key
        tag = c(f.severity, f"[{_SEVERITY_LABEL[f.severity]}]")
        lines.append(f"  {tag} {f.category}: {f.message}")
        if f.detail:
            lines.append(f"           {f.detail}")
    return "\n".join(lines)


def render_json(tables: list[Table], findings: list[Finding]) -> str:
    payload = {
        "summary": summarize(tables, findings),
        "findings": [f.as_dict() for f in findings],
        "tables": [
            {
                "name": t.qualified_name,
                "columns": len(t.columns),
                "primary_key": t.primary_key,
                "foreign_keys": len(t.foreign_keys),
                "indexes": len(t.indexes),
                "rows_estimate": t.stats.live_rows if t.stats else None,
                "size_bytes": t.stats.total_size_bytes if t.stats else None,
            }
            for t in tables
        ],
    }
    return json.dumps(payload, indent=2, default=str)


def render_html(tables: list[Table], findings: list[Finding]) -> str:
    summary = summarize(tables, findings)
    e = html.escape

    rows_html = []
    current_table = object()
    for f in findings:
        key = f.table or "(schema-wide)"
        if key != current_table:
            rows_html.append(
                f'<tr class="group"><td colspan="3">{e(key)}</td></tr>'
            )
            current_table = key
        rows_html.append(
            f'<tr class="sev-{f.severity.value}">'
            f'<td><span class="badge">{_SEVERITY_LABEL[f.severity]}</span></td>'
            f"<td>{e(f.category)}</td>"
            f"<td>{e(f.message)}"
            + (f'<div class="detail">{e(f.detail)}</div>' if f.detail else "")
            + "</td></tr>"
        )

    tables_html = "".join(
        f"<tr><td>{e(t.qualified_name)}</td><td>{len(t.columns)}</td>"
        f"<td>{e(', '.join(t.primary_key) or '-')}</td>"
        f"<td>{len(t.foreign_keys)}</td><td>{len(t.indexes)}</td>"
        f"<td>{t.stats.live_rows:,}</td>"
        f"<td>{_fmt_bytes(t.stats.total_size_bytes)}</td></tr>"
        for t in tables
        if t.stats
    )

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>pg_schema_analyzer report</title>
<style>
  body {{ font-family: -apple-system, Segoe UI, Helvetica, Arial, sans-serif;
          margin: 2rem; color: #1a1a1a; background: #fafafa; }}
  h1 {{ font-size: 1.4rem; }}
  .summary {{ display: flex; gap: 1.5rem; margin-bottom: 1.5rem; flex-wrap: wrap; }}
  .stat {{ background: #fff; border: 1px solid #ddd; border-radius: 8px;
           padding: 0.75rem 1rem; min-width: 8rem; }}
  .stat .n {{ font-size: 1.3rem; font-weight: 600; display: block; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff;
           margin-bottom: 2rem; }}
  th, td {{ text-align: left; padding: 0.4rem 0.6rem; border-bottom: 1px solid #eee;
            font-size: 0.9rem; vertical-align: top; }}
  th {{ background: #f0f0f0; }}
  tr.group td {{ background: #eef2f7; font-weight: 600; padding-top: 0.6rem; }}
  .badge {{ font-size: 0.72rem; font-weight: 700; padding: 0.1rem 0.4rem;
            border-radius: 4px; color: #fff; }}
  .sev-critical .badge {{ background: #c0392b; }}
  .sev-warning .badge {{ background: #d68910; }}
  .sev-info .badge {{ background: #2471a3; }}
  .detail {{ color: #666; font-size: 0.82rem; margin-top: 0.15rem; }}
</style>
</head>
<body>
<h1>pg_schema_analyzer report</h1>
<div class="summary">
  <div class="stat"><span class="n">{summary['tables']}</span>tables</div>
  <div class="stat"><span class="n">{summary['total_rows_estimate']:,}</span>rows (est.)</div>
  <div class="stat"><span class="n">{_fmt_bytes(summary['total_size_bytes'])}</span>total size</div>
  <div class="stat sev-critical"><span class="n">{summary['findings_critical']}</span>critical</div>
  <div class="stat sev-warning"><span class="n">{summary['findings_warning']}</span>warning</div>
  <div class="stat sev-info"><span class="n">{summary['findings_info']}</span>info</div>
</div>

<h2>Findings</h2>
<table>
<tr><th>Severity</th><th>Category</th><th>Message</th></tr>
{''.join(rows_html) if rows_html else '<tr><td colspan="3">No issues found.</td></tr>'}
</table>

<h2>Tables</h2>
<table>
<tr><th>Table</th><th>Columns</th><th>Primary key</th><th>FKs</th><th>Indexes</th><th>Rows (est.)</th><th>Size</th></tr>
{tables_html}
</table>
</body>
</html>
"""
