from __future__ import annotations

import argparse
import getpass
import sys

from .checks import ALL_CHECKS, run_checks
from .db import SchemaInspector
from .dsn import build_dsn
from .models import Severity
from .report import render_html, render_json, render_text

_SEVERITY_ORDER = [Severity.CRITICAL, Severity.WARNING, Severity.INFO]


def _build_dsn(args: argparse.Namespace) -> str:
    if args.dsn:
        return args.dsn

    if not args.host and not args.dbname:
        # No connection details given at all: let libpq fall back to
        # PGHOST/PGDATABASE/... environment variables / ~/.pgpass.
        return ""

    password = args.password
    if args.ask_password:
        password = getpass.getpass("Password: ")

    return build_dsn(
        host=args.host,
        port=args.port,
        dbname=args.dbname,
        user=args.user,
        password=password,
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pg_schema_analyzer",
        description="Analyze a PostgreSQL database's schema design and "
        "flag common structural problems.",
    )
    conn = p.add_argument_group("connection")
    conn.add_argument(
        "--dsn",
        help="Full libpq connection string / URI, e.g. "
        "postgresql://user:pass@host:5432/dbname. "
        "Takes precedence over the individual --host/--user/... flags. "
        "If nothing is given, falls back to PG* environment variables.",
    )
    conn.add_argument("--host", help="Database host")
    conn.add_argument("--port", type=int, help="Database port (default 5432)")
    conn.add_argument("--dbname", "-d", help="Database name")
    conn.add_argument("--user", "-U", help="Database user")
    conn.add_argument("--password", help="Database password (prefer --ask-password)")
    conn.add_argument(
        "--ask-password",
        "-W",
        action="store_true",
        help="Prompt for the password instead of passing it on the CLI",
    )

    scope = p.add_argument_group("scope")
    scope.add_argument(
        "--schema", "-n", default="public", help="Schema to analyze (default: public)"
    )
    scope.add_argument(
        "--exclude-table",
        action="append",
        default=[],
        metavar="TABLE",
        help="Table to skip; may be given multiple times",
    )

    out = p.add_argument_group("output")
    out.add_argument(
        "--format",
        "-f",
        choices=["text", "json", "html"],
        default="text",
        help="Output format (default: text)",
    )
    out.add_argument("--output", "-o", help="Write report to this file instead of stdout")
    out.add_argument(
        "--min-severity",
        choices=["critical", "warning", "info"],
        default="info",
        help="Only report findings at or above this severity (default: info)",
    )
    out.add_argument("--no-color", action="store_true", help="Disable ANSI colors in text output")

    p.add_argument(
        "--list-checks",
        action="store_true",
        help="Print the available checks and exit",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_checks:
        for check in ALL_CHECKS:
            name = check.__name__.removeprefix("check_")
            doc = (check.__doc__ or "").strip().splitlines()[0] if check.__doc__ else ""
            print(f"{name:32s} {doc}")
        return 0

    dsn = _build_dsn(args)

    try:
        inspector = SchemaInspector(dsn)
    except Exception as exc:  # noqa: BLE001 - surface any connection error to the user
        print(f"error: could not connect to database: {exc}", file=sys.stderr)
        return 2

    with inspector:
        if not inspector.schema_exists(args.schema):
            print(f"error: schema '{args.schema}' does not exist", file=sys.stderr)
            return 2

        tables = inspector.load_schema(args.schema, exclude=set(args.exclude_table))

    if not tables:
        print(f"error: schema '{args.schema}' has no tables", file=sys.stderr)
        return 2

    findings = run_checks(tables)

    min_rank = Severity(args.min_severity).rank
    findings = [f for f in findings if f.severity.rank <= min_rank]

    if args.format == "text":
        output = render_text(tables, findings, color=not args.no_color and not args.output)
    elif args.format == "json":
        output = render_json(tables, findings)
    else:
        output = render_html(tables, findings)

    if args.output:
        with open(args.output, "w") as fh:
            fh.write(output)
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(output)

    has_critical = any(f.severity == Severity.CRITICAL for f in findings)
    return 1 if has_critical else 0


if __name__ == "__main__":
    sys.exit(main())
