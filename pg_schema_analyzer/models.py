"""Data structures shared across db introspection, checks, and reporting."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Severity(Enum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        return {Severity.CRITICAL: 0, Severity.WARNING: 1, Severity.INFO: 2}[self]


@dataclass
class Column:
    name: str
    data_type: str
    not_null: bool
    default: str | None
    identity: bool  # GENERATED ... AS IDENTITY
    comment: str | None = None


@dataclass
class ForeignKey:
    name: str
    columns: list[str]
    ref_table: str
    ref_columns: list[str]
    on_delete: str
    on_update: str


@dataclass
class Index:
    name: str
    columns: list[str]
    is_unique: bool
    is_primary: bool
    is_valid: bool
    definition: str
    size_bytes: int
    scans: int | None  # idx_scan from pg_stat_user_indexes; None if unavailable


@dataclass
class Constraint:
    name: str
    kind: str  # "unique" | "check"
    definition: str
    columns: list[str] = field(default_factory=list)


@dataclass
class TableStats:
    live_rows: int
    dead_rows: int
    seq_scans: int
    idx_scans: int
    total_size_bytes: int
    last_vacuum: str | None
    last_autovacuum: str | None
    last_analyze: str | None


@dataclass
class Table:
    schema: str
    name: str
    columns: list[Column] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    indexes: list[Index] = field(default_factory=list)
    constraints: list[Constraint] = field(default_factory=list)
    stats: TableStats | None = None

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}"

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass
class Finding:
    severity: Severity
    category: str
    table: str  # qualified name, or "" for schema-wide findings
    message: str
    detail: str = ""

    def as_dict(self) -> dict:
        return {
            "severity": self.severity.value,
            "category": self.category,
            "table": self.table,
            "message": self.message,
            "detail": self.detail,
        }
