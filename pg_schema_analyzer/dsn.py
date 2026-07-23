"""Helpers for building libpq keyword=value connection strings."""

from __future__ import annotations


def quote_dsn_value(value: str) -> str:
    """Escape a value for a libpq keyword=value connection string."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def build_dsn(
    host: str | None = None,
    port: int | str | None = None,
    dbname: str | None = None,
    user: str | None = None,
    password: str | None = None,
    sslmode: str | None = None,
) -> str:
    """Build a libpq keyword=value connection string from discrete parts.

    Returns an empty string if nothing is given, so callers can fall back
    to PG* environment variables / ~/.pgpass via psycopg2.connect("").
    """
    parts = {
        "host": host,
        "port": str(port) if port else None,
        "dbname": dbname,
        "user": user,
        "password": password,
        "sslmode": sslmode,
    }
    return " ".join(
        f"{k}={quote_dsn_value(str(v))}" for k, v in parts.items() if v
    )
