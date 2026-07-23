# pg_schema_analyzer

A CLI and a Streamlit dashboard that connect to a PostgreSQL database,
introspect a schema via `pg_catalog`, and flag common design problems:
missing primary keys, foreign keys without a covering index,
duplicate/redundant/unused indexes, `timestamp` vs `timestamptz`, naming
issues, table bloat, circular FK dependencies, and more. Live connections
are read-only (opened with `SET SESSION CHARACTERISTICS AS TRANSACTION READ
ONLY`) and never touch table data — every check runs off catalog and
`pg_stat_*` metadata.

The dashboard can also analyze a `.sql` dump you upload instead of a live
connection — see [Analyzing an uploaded dump](#analyzing-an-uploaded-dump-no-live-db-needed).

## Install

```bash
pip install -r requirements.txt
```

Requires Python 3.10+ and network access to the target Postgres server. The
dump-upload feature additionally requires a local PostgreSQL server binary
(`initdb`/`pg_ctl`/`psql`) — see that section below; the Docker image
includes it.

## Streamlit dashboard

```bash
streamlit run streamlit_app.py
```

Opens an interactive UI in the sidebar: pick a connection method
(connection fields, a full DSN, or an uploaded dump — see below), discover
schemas, run the analysis, then browse findings (filterable, with a
findings-by-category chart), drill into any table's columns/FKs/indexes,
and download the report as JSON, HTML, or CSV.

## CLI usage

```bash
python -m pg_schema_analyzer --dsn "postgresql://user:pass@host:5432/dbname"
```

Or without a full DSN:

```bash
python -m pg_schema_analyzer --host localhost --dbname mydb --user myuser --ask-password
```

With no connection flags at all, it falls back to standard libpq environment
variables (`PGHOST`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`, `~/.pgpass`, ...).

### Common options

| Flag | Purpose |
| --- | --- |
| `--schema, -n` | Schema to analyze (default: `public`) |
| `--exclude-table TABLE` | Skip a table; repeatable |
| `--format, -f` | `text` (default), `json`, or `html` |
| `--output, -o FILE` | Write the report to a file instead of stdout |
| `--min-severity` | Only show `critical`, `warning`, or `info` (default) and above |
| `--list-checks` | Print all available checks and exit |

Examples:

```bash
# Full HTML report for the "app" schema
python -m pg_schema_analyzer --dsn "$DATABASE_URL" --schema app --format html -o report.html

# Just the critical stuff, for a CI gate (exits 1 if any critical finding exists)
python -m pg_schema_analyzer --dsn "$DATABASE_URL" --min-severity critical
```

The process exit code is `1` if any `critical` finding was reported, `0`
otherwise (before `--min-severity` filtering is applied to the exit-code
check), and `2` on connection/usage errors — handy for CI.

## What it checks

Run `python -m pg_schema_analyzer --list-checks` for the exact list. Roughly:

- **Structural**: missing primary key, invalid (failed `CONCURRENTLY`) indexes
- **Foreign keys**: FK columns without a covering index, columns that look
  like FKs (`*_id`) but aren't declared, circular FK dependencies between
  tables
- **Indexes**: exact duplicates, one index whose columns are a prefix of
  another (redundant), indexes with zero scans since the last stats reset
- **Types & naming**: `timestamp` instead of `timestamptz`, `serial`-style
  defaults instead of `GENERATED ... AS IDENTITY`, boolean-sounding column
  names (`is_*`, `has_*`) not typed `boolean`, non-snake_case identifiers,
  reserved-keyword identifiers
- **Runtime signals** (from `pg_stat_user_tables`): dead-tuple ratio (bloat),
  sequential-scan-heavy tables

Each finding has a severity (`critical` / `warning` / `info`) and, where
useful, a short explanation of *why* it matters — heuristic-based checks
(like "possible missing FK") are labeled as such since they need a human to
confirm before acting.

## Analyzing an uploaded dump (no live DB needed)

In the dashboard, choose **Upload SQL dump** and pick a plain-text
`pg_dump`/`pg_dumpall` **schema-only** file (not the custom/tar `-Fc`/`-Ft`
format). Hand-parsing arbitrary dump SQL is brittle — dollar-quoted
function bodies, `\connect`/`\restrict` meta-commands, partitioned tables,
etc. are easy to get subtly wrong — so instead the file is loaded into a
real, throwaway PostgreSQL server that this tool starts on demand, and then
introspected with the exact same `pg_catalog` queries the live-connection
path uses. That scratch instance:

- listens **only** on a private Unix socket in a per-run temp directory —
  never on the network;
- is destroyed (data directory removed) when you upload a new file, click
  **Stop scratch instance**, or the app process exits;
- is used purely as a parser/materializer for the dump you supply — it's
  never pointed at a real/production database.

A `pg_dumpall`-style file can contain multiple `CREATE DATABASE`
statements; after loading, pick which database to inspect from the
sidebar, same as picking a schema.

This needs `initdb`, `pg_ctl`, and `psql` on the host (from a local
PostgreSQL install, e.g. `apt-get install postgresql`); the Docker image
bundles them. The scratch server generates the `en_US.UTF-8` locale at
image build time, since that's what most dumps declare for their databases
— a dump created with a different server locale may fail to load with a
"locale ... does not exist" error.

## Docker

```bash
docker build -t pg_schema_analyzer .
docker run --rm -p 8080:8080 pg_schema_analyzer
```

Then open http://localhost:8080. The image runs as a non-root user, listens
on `$PORT` (defaults to `8080` if unset, matching Cloud Run's own default),
and bundles a local PostgreSQL server binary purely to support the
upload-a-dump feature above (never used to serve network traffic). `tini`
is PID 1 so `SIGTERM` (container stop / Cloud Run scale-down) reaches
Streamlit directly and any `postgres` child processes get reaped instead of
turning into zombies.

To point the dashboard at a database on your host from inside the
container, use `--network host` (Linux) or `host.docker.internal` as the
hostname (Docker Desktop).

### Deploying to Cloud Run

```bash
gcloud run deploy pg-schema-analyzer \
  --source . \
  --region=REGION \
  --memory=1Gi \
  --cpu=1 \
  --no-cpu-throttling \
  --concurrency=1 \
  --max-instances=1 \
  --timeout=3600 \
  --no-allow-unauthenticated
```

Those flags aren't arbitrary — this app's architecture has real
implications for a stateless, auto-scaling platform:

- **`--no-allow-unauthenticated` (do not skip this).** The dashboard has no
  login of its own: it's a form that accepts arbitrary DB credentials and,
  in upload mode, arbitrary SQL executed as a superuser against a scratch
  instance. Left public, it's an open door. Put it behind Cloud Run's IAM
  auth (`gcloud run services proxy` / an authenticated invoker) or IAP —
  don't rely on obscurity.
- **`--no-cpu-throttling` ("CPU always allocated").** By default Cloud Run
  only schedules CPU while handling a request. The scratch PostgreSQL
  server the upload feature spawns is a *background* process that needs to
  keep running between the request that started it and the ones that query
  it — without this flag it can get starved and stall or time out.
- **`--concurrency=1 --max-instances=1`.** Each scratch instance and each
  analysis result lives in one Streamlit session's memory on one container
  instance. Cloud Run can run multiple instances and route concurrent
  requests to any of them; a second instance won't have the first one's
  scratch database or session state. This pins the service to a single
  instance handling one session at a time — appropriate for an internal
  review tool, not for many simultaneous users. (A shared external Postgres
  for scratch state, or dropping the upload feature, would be needed to
  scale beyond that.)
- **`--memory=1Gi`** (or more). Uploaded files are buffered in memory, then
  again as a live Postgres instance loading them; Cloud Run's default
  512MiB is tight for anything but small dumps.
- **`--timeout=3600`.** Cloud Run's default 5-minute request timeout also
  bounds how long a Streamlit WebSocket session (and thus an in-progress
  scratch-instance session) can stay alive.
- Cloud Run always sets `PORT` (usually `8080`) and expects the container
  to listen on it — this is what the Dockerfile's `${PORT:-8080}` handles;
  a hardcoded port is the most common reason a Cloud Run deploy fails with
  *"container failed to start and listen on the port"*.

If you only need the live-connection modes (not dump upload) and want a
lighter, horizontally-scalable deployment, that combination — drop
`--concurrency=1`/`--max-instances=1`, and consider trimming the image
down by not installing the `postgresql` server package — is the better fit.

## Project layout

```
pg_schema_analyzer/
  db.py         # pg_catalog / pg_stat_* introspection -> Table/Column/... models
  models.py     # dataclasses shared across the tool
  checks.py     # one function per check, all List[Table] -> List[Finding]
  report.py     # text / JSON / HTML rendering
  dsn.py        # libpq connection-string building, shared by cli.py and streamlit_app.py
  scratch_db.py # ephemeral PostgreSQL instance for the dump-upload feature
  cli.py        # argument parsing and orchestration for the CLI
streamlit_app.py # the dashboard
```

To add a check: write a function in `checks.py` with the signature
`(tables: list[Table]) -> list[Finding]` and add it to `ALL_CHECKS`. Both
the CLI and the dashboard pick it up automatically.
