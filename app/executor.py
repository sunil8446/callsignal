"""Query execution against the warehouse.

Local mode: DuckDB opened READ-ONLY with external file/network access disabled, so
even SQL that somehow got past the guardrails cannot write or read outside the
warehouse. Queries run under a timeout and are interrupted when it expires.
A BigQuery executor (read-only service account, dry-run byte cap) replaces this in the cloud.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb


class QueryTimeout(Exception):
    pass


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list]
    bytes_scanned: int | None = None  # populated by the BigQuery executor


class DuckDBExecutor:
    def __init__(self, path: Path, timeout_s: float = 10.0):
        if not path.exists():
            raise RuntimeError(f"warehouse not found at {path}; run `dbt build` first")
        self.con = duckdb.connect(
            str(path), read_only=True,
            config={"enable_external_access": False, "autoinstall_known_extensions": False,
                    "autoload_known_extensions": False},
        )
        self.con.execute("SET lock_configuration = true")
        self.timeout_s = timeout_s

    def run(self, sql: str) -> QueryResult:
        cur = self.con.cursor()
        out: dict = {}

        def target():
            try:
                rel = cur.execute(sql)
                out["columns"] = [d[0] for d in rel.description]
                out["rows"] = [list(r) for r in rel.fetchall()]
            except Exception as e:  # surfaced to caller below
                out["error"] = e

        t = threading.Thread(target=target, daemon=True)
        t.start()
        t.join(self.timeout_s)
        if t.is_alive():
            cur.interrupt()
            t.join(2)
            raise QueryTimeout(f"query exceeded {self.timeout_s}s")
        cur.close()
        if "error" in out:
            raise out["error"]
        return QueryResult(out["columns"], out["rows"])

    def governed_columns(self) -> dict[str, list[tuple[str, str]]]:
        rows = self.con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'governed' ORDER BY table_name, ordinal_position"
        ).fetchall()
        cols: dict[str, list[tuple[str, str]]] = {}
        for t, c, ty in rows:
            cols.setdefault(t, []).append((c, ty))
        return cols

    def data_complete_through(self) -> date:
        return self.con.execute("SELECT data_complete_through FROM governed.gov_data_freshness").fetchone()[0]
