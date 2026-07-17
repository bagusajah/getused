# PostgreSQL Log Analyzer

A Streamlit dashboard that parses PostgreSQL log files and surfaces issues:
errors, slow queries, deadlocks, lock waits, and suspicious connection
patterns.

## Features

- Upload one or more `.log`, `.csv`, or `.gz` log files
- Auto-detects **stderr** format (with configurable `log_line_prefix`) and
  **csvlog** format
- Streaming/chunked parsing with bounded memory use, so large files don't
  need to be loaded whole
- Dashboard sections:
  1. Summary (time range, entry counts by severity)
  2. Error timeline chart, colored by severity
  3. Top error messages, normalized so identical errors group together
  4. Slow queries (from `duration:` lines), sorted by duration
  5. Deadlocks and lock waits
  6. Connection analysis, including brute-force login detection
  7. Plain-language findings with severity ratings
- Export the full report as a standalone HTML file

## Setup

```bash
cd pg_log_analyzer
pip install -r requirements.txt
```

## Run

```bash
streamlit run app.py
```

Then open the local URL Streamlit prints (default `http://localhost:8501`),
upload your log file(s), and adjust the sidebar settings if needed:

- **log_line_prefix** — must match your `postgresql.conf` setting
  (default: `%m [%p] %u@%d `). Ignored for csvlog files, since those already
  have structured columns.
- **Timeline bucket size**, **top error patterns**, **slow query
  threshold/limit**, and **brute-force detection thresholds** are all
  tunable in the sidebar.

## Tests

```bash
cd pg_log_analyzer
pytest tests/
```

## Project layout

| File | Purpose |
|---|---|
| `parser.py` | Streaming parser for stderr and csvlog formats |
| `normalize.py` | Strips literals from messages/queries so duplicates group together |
| `analysis.py` | Single-pass, memory-bounded aggregation and issue detection |
| `report.py` | Standalone HTML report renderer |
| `app.py` | Streamlit UI |
| `tests/` | Unit tests for the parser and analysis engine |
