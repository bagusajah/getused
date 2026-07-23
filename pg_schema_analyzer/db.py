"""PostgreSQL catalog introspection.

All schema metadata is read from pg_catalog / information_schema and from
pg_stat_user_tables / pg_stat_user_indexes for the runtime-usage signals
(dead tuples, index scan counts) that the checks rely on.
"""

from __future__ import annotations

import psycopg2
import psycopg2.extras

from .models import Column, ForeignKey, Index, Constraint, Table, TableStats

_FK_ACTION = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


class SchemaInspector:
    def __init__(self, dsn: str):
        self._conn = psycopg2.connect(dsn)
        self._conn.set_session(readonly=True, autocommit=True)

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "SchemaInspector":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _query(self, sql: str, params: tuple | None = None) -> list[dict]:
        with self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(sql, params)
            return [dict(row) for row in cur.fetchall()]

    def schema_exists(self, schema: str) -> bool:
        rows = self._query("SELECT 1 FROM pg_namespace WHERE nspname = %s", (schema,))
        return bool(rows)

    def list_schemas(self) -> list[str]:
        """User-facing schemas, i.e. excluding system/toast/temp namespaces."""
        rows = self._query(
            """
            SELECT nspname
            FROM pg_namespace
            WHERE nspname NOT IN ('pg_catalog', 'information_schema')
              AND nspname NOT LIKE 'pg\\_toast%'
              AND nspname NOT LIKE 'pg\\_temp%'
            ORDER BY nspname
            """
        )
        return [r["nspname"] for r in rows]

    def list_tables(self, schema: str, exclude: set[str]) -> list[tuple[int, str]]:
        rows = self._query(
            """
            SELECT c.oid, c.relname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = %s AND c.relkind = 'r'
            ORDER BY c.relname
            """,
            (schema,),
        )
        return [(r["oid"], r["relname"]) for r in rows if r["relname"] not in exclude]

    def _columns(self, oid: int) -> list[Column]:
        rows = self._query(
            """
            SELECT a.attname AS name,
                   format_type(a.atttypid, a.atttypmod) AS data_type,
                   a.attnotnull AS not_null,
                   pg_get_expr(ad.adbin, ad.adrelid) AS default_value,
                   a.attidentity AS identity_kind,
                   col_description(a.attrelid, a.attnum) AS comment
            FROM pg_attribute a
            LEFT JOIN pg_attrdef ad
                   ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
            WHERE a.attrelid = %s AND a.attnum > 0 AND NOT a.attisdropped
            ORDER BY a.attnum
            """,
            (oid,),
        )
        return [
            Column(
                name=r["name"],
                data_type=r["data_type"],
                not_null=r["not_null"],
                default=r["default_value"],
                identity=r["identity_kind"] != "",
                comment=r["comment"],
            )
            for r in rows
        ]

    def _primary_key(self, oid: int) -> list[str]:
        rows = self._query(
            """
            SELECT a.attname AS name
            FROM pg_index i
            JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON true
            JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
            WHERE i.indrelid = %s AND i.indisprimary
            ORDER BY k.ord
            """,
            (oid,),
        )
        return [r["name"] for r in rows]

    def _foreign_keys(self, oid: int) -> list[ForeignKey]:
        rows = self._query(
            """
            SELECT con.conname AS name,
                   con.confupdtype AS on_update,
                   con.confdeltype AS on_delete,
                   con.confrelid::regclass::text AS ref_table,
                   (SELECT array_agg(att.attname ORDER BY x.n)
                      FROM unnest(con.conkey) WITH ORDINALITY AS x(attnum, n)
                      JOIN pg_attribute att
                        ON att.attrelid = con.conrelid AND att.attnum = x.attnum
                   ) AS columns,
                   (SELECT array_agg(att.attname ORDER BY x.n)
                      FROM unnest(con.confkey) WITH ORDINALITY AS x(attnum, n)
                      JOIN pg_attribute att
                        ON att.attrelid = con.confrelid AND att.attnum = x.attnum
                   ) AS ref_columns
            FROM pg_constraint con
            WHERE con.contype = 'f' AND con.conrelid = %s
            """,
            (oid,),
        )
        return [
            ForeignKey(
                name=r["name"],
                columns=list(r["columns"] or []),
                ref_table=r["ref_table"],
                ref_columns=list(r["ref_columns"] or []),
                on_delete=_FK_ACTION.get(r["on_delete"], r["on_delete"]),
                on_update=_FK_ACTION.get(r["on_update"], r["on_update"]),
            )
            for r in rows
        ]

    def _indexes(self, oid: int) -> list[Index]:
        rows = self._query(
            """
            SELECT ic.relname AS name,
                   ix.indisunique AS is_unique,
                   ix.indisprimary AS is_primary,
                   ix.indisvalid AS is_valid,
                   pg_get_indexdef(ix.indexrelid) AS definition,
                   pg_relation_size(ix.indexrelid) AS size_bytes,
                   st.idx_scan AS scans,
                   (SELECT array_agg(
                              CASE WHEN a.attname IS NOT NULL THEN a.attname
                                   ELSE pg_get_indexdef(ix.indexrelid, k.ord::int, true)
                              END ORDER BY k.ord)
                      FROM unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord)
                      LEFT JOIN pg_attribute a
                             ON a.attrelid = ix.indrelid AND a.attnum = k.attnum
                   ) AS columns
            FROM pg_index ix
            JOIN pg_class ic ON ic.oid = ix.indexrelid
            LEFT JOIN pg_stat_user_indexes st ON st.indexrelid = ix.indexrelid
            WHERE ix.indrelid = %s
            ORDER BY ic.relname
            """,
            (oid,),
        )
        return [
            Index(
                name=r["name"],
                columns=list(r["columns"] or []),
                is_unique=r["is_unique"],
                is_primary=r["is_primary"],
                is_valid=r["is_valid"],
                definition=r["definition"],
                size_bytes=r["size_bytes"] or 0,
                scans=r["scans"],
            )
            for r in rows
        ]

    def _constraints(self, oid: int) -> list[Constraint]:
        rows = self._query(
            """
            SELECT con.conname AS name,
                   con.contype AS kind,
                   pg_get_constraintdef(con.oid) AS definition,
                   (SELECT array_agg(att.attname ORDER BY x.n)
                      FROM unnest(con.conkey) WITH ORDINALITY AS x(attnum, n)
                      JOIN pg_attribute att
                        ON att.attrelid = con.conrelid AND att.attnum = x.attnum
                   ) AS columns
            FROM pg_constraint con
            WHERE con.conrelid = %s AND con.contype IN ('u', 'c')
            """,
            (oid,),
        )
        kind_map = {"u": "unique", "c": "check"}
        return [
            Constraint(
                name=r["name"],
                kind=kind_map.get(r["kind"], r["kind"]),
                definition=r["definition"],
                columns=list(r["columns"] or []),
            )
            for r in rows
        ]

    def _stats(self, oid: int) -> TableStats | None:
        rows = self._query(
            """
            SELECT COALESCE(s.n_live_tup, 0) AS live_rows,
                   COALESCE(s.n_dead_tup, 0) AS dead_rows,
                   COALESCE(s.seq_scan, 0) AS seq_scans,
                   COALESCE(s.idx_scan, 0) AS idx_scans,
                   pg_total_relation_size(%s) AS total_size_bytes,
                   s.last_vacuum::text,
                   s.last_autovacuum::text,
                   s.last_analyze::text
            FROM pg_stat_user_tables s
            WHERE s.relid = %s
            """,
            (oid, oid),
        )
        if not rows:
            return None
        r = rows[0]
        return TableStats(
            live_rows=r["live_rows"],
            dead_rows=r["dead_rows"],
            seq_scans=r["seq_scans"],
            idx_scans=r["idx_scans"],
            total_size_bytes=r["total_size_bytes"] or 0,
            last_vacuum=r["last_vacuum"],
            last_autovacuum=r["last_autovacuum"],
            last_analyze=r["last_analyze"],
        )

    def load_schema(self, schema: str, exclude: set[str] | None = None) -> list[Table]:
        exclude = exclude or set()
        tables = []
        for oid, name in self.list_tables(schema, exclude):
            t = Table(schema=schema, name=name)
            t.columns = self._columns(oid)
            t.primary_key = self._primary_key(oid)
            t.foreign_keys = self._foreign_keys(oid)
            t.indexes = self._indexes(oid)
            t.constraints = self._constraints(oid)
            t.stats = self._stats(oid)
            tables.append(t)
        return tables
