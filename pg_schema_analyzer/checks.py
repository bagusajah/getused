"""Schema design checks.

Each check is a plain function: List[Table] -> List[Finding]. They only
look at metadata already loaded by SchemaInspector.load_schema, so they run
fast and never touch table data. Register new checks in ALL_CHECKS.
"""

from __future__ import annotations

import re

from .models import Finding, Severity, Table

_SNAKE_CASE = re.compile(r"^[a-z_][a-z0-9_]*$")

# A subset of PostgreSQL *reserved* keywords (i.e. cannot be used as an
# identifier without quoting) that commonly show up as table/column names.
_RESERVED_WORDS = {
    "all", "analyse", "analyze", "and", "any", "array", "as", "asc",
    "asymmetric", "authorization", "between", "binary", "both", "case",
    "cast", "check", "collate", "column", "constraint", "create", "cross",
    "current_date", "current_role", "current_time", "current_timestamp",
    "current_user", "default", "deferrable", "desc", "distinct", "do",
    "else", "end", "except", "false", "for", "foreign", "freeze", "from",
    "full", "grant", "group", "having", "in", "initially", "inner",
    "intersect", "into", "is", "isnull", "join", "leading", "left", "like",
    "limit", "localtime", "localtimestamp", "natural", "not", "notnull",
    "null", "offset", "on", "only", "or", "order", "outer", "overlaps",
    "placing", "primary", "references", "right", "select", "session_user",
    "similar", "some", "symmetric", "table", "then", "to", "trailing",
    "true", "union", "unique", "user", "using", "when", "where", "window",
    "with",
}

_BOOLEAN_PREFIXES = ("is_", "has_", "can_", "should_", "was_", "did_")


def check_missing_primary_key(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        if not t.primary_key:
            findings.append(
                Finding(
                    Severity.CRITICAL,
                    "missing-primary-key",
                    t.qualified_name,
                    f"Table '{t.name}' has no primary key.",
                    "Without a PK, rows can't be reliably referenced, "
                    "replication (logical replication in particular) and "
                    "most ORMs will misbehave.",
                )
            )
    return findings


def check_fk_without_index(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for fk in t.foreign_keys:
            covered = any(
                idx.columns[: len(fk.columns)] == fk.columns for idx in t.indexes
            )
            if not covered:
                findings.append(
                    Finding(
                        Severity.WARNING,
                        "fk-without-index",
                        t.qualified_name,
                        f"Foreign key '{fk.name}' ({', '.join(fk.columns)}) "
                        f"-> {fk.ref_table} has no covering index.",
                        "Joins against the referenced table and deletes/"
                        "updates on the parent (for ON DELETE/UPDATE "
                        "CASCADE) will require a seq scan of this table.",
                    )
                )
    return findings


def check_possible_missing_fk(tables: list[Table]) -> list[Finding]:
    table_names = {t.name for t in tables}
    findings = []
    for t in tables:
        fk_columns = {c for fk in t.foreign_keys for c in fk.columns}
        for col in t.columns:
            if col.name in fk_columns or col.name in t.primary_key:
                continue
            m = re.fullmatch(r"(.+)_(id|uuid)", col.name)
            if not m:
                continue
            base = m.group(1)
            candidates = {base, base + "s", base.rstrip("y") + "ies"}
            if candidates & table_names:
                findings.append(
                    Finding(
                        Severity.INFO,
                        "possible-missing-fk",
                        t.qualified_name,
                        f"Column '{col.name}' looks like a reference to "
                        f"table '{base}' but has no FK constraint.",
                        "Heuristic based on naming; verify manually before "
                        "adding a constraint.",
                    )
                )
    return findings


def check_duplicate_and_redundant_indexes(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        non_pk = [idx for idx in t.indexes if not idx.is_primary]
        for i, a in enumerate(non_pk):
            for b in non_pk[i + 1 :]:
                if a.columns == b.columns:
                    findings.append(
                        Finding(
                            Severity.WARNING,
                            "duplicate-index",
                            t.qualified_name,
                            f"Indexes '{a.name}' and '{b.name}' cover the "
                            f"exact same columns ({', '.join(a.columns)}).",
                            "One of them can likely be dropped; duplicate "
                            "indexes cost write throughput and storage for "
                            "no read benefit.",
                        )
                    )
                elif len(a.columns) < len(b.columns) and b.columns[: len(a.columns)] == a.columns:
                    findings.append(
                        Finding(
                            Severity.INFO,
                            "redundant-index",
                            t.qualified_name,
                            f"Index '{a.name}' ({', '.join(a.columns)}) is a "
                            f"column prefix of '{b.name}' "
                            f"({', '.join(b.columns)}).",
                            "Postgres can use the wider index for queries "
                            "that only filter on the prefix, so the "
                            "narrower index may be redundant.",
                        )
                    )
    return findings


def check_unused_indexes(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for idx in t.indexes:
            if idx.is_primary or idx.is_unique or idx.scans is None:
                continue
            if idx.scans == 0:
                findings.append(
                    Finding(
                        Severity.INFO,
                        "unused-index",
                        t.qualified_name,
                        f"Index '{idx.name}' has never been scanned "
                        f"({idx.size_bytes / 1024:.0f} KiB).",
                        "Based on pg_stat_user_indexes since the last stats "
                        "reset/restart -- confirm the counter has had time "
                        "to accumulate before dropping the index.",
                    )
                )
    return findings


def check_invalid_indexes(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for idx in t.indexes:
            if not idx.is_valid:
                findings.append(
                    Finding(
                        Severity.CRITICAL,
                        "invalid-index",
                        t.qualified_name,
                        f"Index '{idx.name}' is marked invalid.",
                        "Usually the result of a failed CREATE INDEX "
                        "CONCURRENTLY. It is not used by the planner and "
                        "should be dropped and rebuilt.",
                    )
                )
    return findings


def check_naming_convention(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        if not _SNAKE_CASE.match(t.name):
            findings.append(
                Finding(
                    Severity.INFO,
                    "naming-convention",
                    t.qualified_name,
                    f"Table name '{t.name}' is not snake_case.",
                    "Mixed-case identifiers require double-quoting in "
                    "every query, which is easy to forget.",
                )
            )
        for col in t.columns:
            if not _SNAKE_CASE.match(col.name):
                findings.append(
                    Finding(
                        Severity.INFO,
                        "naming-convention",
                        t.qualified_name,
                        f"Column '{col.name}' is not snake_case.",
                    )
                )
    return findings


def check_reserved_words(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        if t.name.lower() in _RESERVED_WORDS:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "reserved-word",
                    t.qualified_name,
                    f"Table name '{t.name}' is a reserved SQL keyword.",
                )
            )
        for col in t.columns:
            if col.name.lower() in _RESERVED_WORDS:
                findings.append(
                    Finding(
                        Severity.WARNING,
                        "reserved-word",
                        t.qualified_name,
                        f"Column '{col.name}' is a reserved SQL keyword.",
                        "Requires quoting everywhere it's referenced; easy "
                        "to trip up hand-written SQL and some ORMs.",
                    )
                )
    return findings


def check_timestamp_without_timezone(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for col in t.columns:
            if col.data_type == "timestamp without time zone":
                findings.append(
                    Finding(
                        Severity.WARNING,
                        "timestamp-without-timezone",
                        t.qualified_name,
                        f"Column '{col.name}' is timestamp without time "
                        f"zone.",
                        "Storing wall-clock time without a zone is a "
                        "common source of bugs across DST/multi-region "
                        "deployments; timestamptz is almost always right.",
                    )
                )
    return findings


def check_serial_vs_identity(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for col in t.columns:
            if col.default and "nextval(" in col.default and not col.identity:
                findings.append(
                    Finding(
                        Severity.INFO,
                        "serial-vs-identity",
                        t.qualified_name,
                        f"Column '{col.name}' uses a sequence default "
                        f"(serial-style) instead of GENERATED ... AS "
                        f"IDENTITY.",
                        "Identity columns (PG10+) avoid the orphaned-"
                        "sequence-privilege issues of serial and are the "
                        "modern recommendation.",
                    )
                )
    return findings


def check_boolean_naming(tables: list[Table]) -> list[Finding]:
    findings = []
    for t in tables:
        for col in t.columns:
            if col.name.startswith(_BOOLEAN_PREFIXES) and col.data_type != "boolean":
                findings.append(
                    Finding(
                        Severity.INFO,
                        "boolean-naming-mismatch",
                        t.qualified_name,
                        f"Column '{col.name}' reads like a boolean flag "
                        f"but is typed '{col.data_type}'.",
                    )
                )
    return findings


def check_wide_tables(tables: list[Table], max_columns: int = 30) -> list[Finding]:
    findings = []
    for t in tables:
        if len(t.columns) > max_columns:
            findings.append(
                Finding(
                    Severity.INFO,
                    "wide-table",
                    t.qualified_name,
                    f"Table has {len(t.columns)} columns (> {max_columns}).",
                    "Consider whether the table is doing too much and "
                    "could be split, e.g. into a 1:1 side table for rarely "
                    "read columns.",
                )
            )
    return findings


def check_table_bloat(tables: list[Table], min_rows: int = 10_000, ratio: float = 0.2) -> list[Finding]:
    findings = []
    for t in tables:
        s = t.stats
        if not s:
            continue
        total = s.live_rows + s.dead_rows
        if total < min_rows:
            continue
        dead_ratio = s.dead_rows / total
        if dead_ratio > ratio:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "table-bloat",
                    t.qualified_name,
                    f"{dead_ratio:.0%} dead tuples "
                    f"({s.dead_rows:,} of {total:,} rows).",
                    "Autovacuum may not be keeping up; check autovacuum "
                    "settings or vacuum thresholds for this table.",
                )
            )
    return findings


def check_seq_scan_heavy(tables: list[Table], min_seq_scans: int = 1000) -> list[Finding]:
    findings = []
    for t in tables:
        s = t.stats
        if not s or s.seq_scans < min_seq_scans:
            continue
        if s.idx_scans == 0 or s.seq_scans > s.idx_scans * 10:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "seq-scan-heavy",
                    t.qualified_name,
                    f"{s.seq_scans:,} sequential scans vs "
                    f"{s.idx_scans:,} index scans.",
                    "May indicate missing indexes for the table's actual "
                    "query patterns; cross-check with pg_stat_statements.",
                )
            )
    return findings


def check_circular_fk_dependencies(tables: list[Table]) -> list[Finding]:
    graph: dict[str, set[str]] = {t.qualified_name: set() for t in tables}
    by_bare_name = {t.name: t.qualified_name for t in tables}
    for t in tables:
        for fk in t.foreign_keys:
            ref = fk.ref_table
            ref_qualified = by_bare_name.get(ref.split(".")[-1], ref)
            if ref_qualified != t.qualified_name:
                graph.setdefault(t.qualified_name, set()).add(ref_qualified)

    findings = []
    seen_cycles: set[frozenset] = set()
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}
    path: list[str] = []

    def dfs(node: str) -> None:
        color[node] = GRAY
        path.append(node)
        for neighbor in graph.get(node, ()):
            if neighbor not in graph:
                continue
            if color[neighbor] == GRAY:
                cycle_start = path.index(neighbor)
                cycle = tuple(path[cycle_start:])
                key = frozenset(cycle)
                if key not in seen_cycles:
                    seen_cycles.add(key)
                    findings.append(
                        Finding(
                            Severity.INFO,
                            "circular-fk-dependency",
                            "",
                            "Circular foreign key dependency: "
                            + " -> ".join(cycle + (cycle[0],)),
                            "Not necessarily wrong, but complicates "
                            "insert/delete ordering and may need deferred "
                            "constraints.",
                        )
                    )
            elif color[neighbor] == WHITE:
                dfs(neighbor)
        path.pop()
        color[node] = BLACK

    for n in graph:
        if color[n] == WHITE:
            dfs(n)
    return findings


ALL_CHECKS = [
    check_missing_primary_key,
    check_fk_without_index,
    check_possible_missing_fk,
    check_duplicate_and_redundant_indexes,
    check_unused_indexes,
    check_invalid_indexes,
    check_naming_convention,
    check_reserved_words,
    check_timestamp_without_timezone,
    check_serial_vs_identity,
    check_boolean_naming,
    check_wide_tables,
    check_table_bloat,
    check_seq_scan_heavy,
    check_circular_fk_dependencies,
]


def run_checks(tables: list[Table], checks=None) -> list[Finding]:
    checks = checks if checks is not None else ALL_CHECKS
    findings: list[Finding] = []
    for check in checks:
        result = check(tables)
        if result:
            findings.extend(result)
    findings.sort(key=lambda f: (f.severity.rank, f.table, f.category))
    return findings
