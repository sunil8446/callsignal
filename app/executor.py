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


class BytesCapExceeded(Exception):
    def __init__(self, estimated: int, cap: int):
        super().__init__(f"dry run estimates {estimated:,} bytes; cap is {cap:,}")
        self.estimated, self.cap = estimated, cap


class BigQueryExecutor:
    """BigQuery executor for Cloud Run.

    The model and guardrails work in one dialect (DuckDB); validated SQL is transpiled
    to BigQuery with sqlglot. Before running, a dry run estimates bytes scanned and the
    query is refused above the cap; the real job also sets maximum_bytes_billed so the
    cap holds even if the estimate were wrong. Runs as a service account that can read
    only the governed dataset (see terraform/).

    Status: running on Cloud Run against BigQuery. DuckDB dayofweek() is Sunday=0 while BigQuery DAYOFWEEK is Sunday=1; the
    transpile subtracts 1 so week arithmetic keeps DuckDB semantics (verified by running
    every golden/held-out reference query on both warehouses).
    """

    def __init__(self, project: str, governed_dataset: str = "governed", bytes_cap: int = 200 * 1024**2,
                 timeout_s: float = 10.0, location: str = "us-central1"):
        from google.cloud import bigquery

        self.bq = bigquery
        self.client = bigquery.Client(project=project, location=location)
        self.project, self.dataset = project, governed_dataset
        self.bytes_cap, self.timeout_s = bytes_cap, timeout_s

    def _to_bigquery(self, sql: str) -> str:
        import sqlglot
        import sqlglot.expressions as exp

        tree = sqlglot.parse_one(sql, read="duckdb")
        # DuckDB dayofweek(): Sunday=0. BigQuery DAYOFWEEK: Sunday=1. Keep DuckDB semantics.
        for node in list(tree.find_all(exp.DayOfWeek)):
            node.replace(exp.paren(exp.Sub(this=node.copy(), expression=exp.Literal.number(1))))
        # BigQuery resolves names inside HAVING to SELECT aliases first; DuckDB to source columns.
        # `SELECT SUM(x) AS x ... HAVING SUM(x) > 0` is therefore an aggregate of an aggregate in
        # BigQuery. Qualify aggregated columns in HAVING with their (single) source table.
        for select in tree.find_all(exp.Select):
            having = select.args.get("having")
            sources = [t for t in select.find_all(exp.Table) if t.find_ancestor(exp.Select) is select]
            if having is None or len(sources) != 1 or select.args.get("joins"):
                continue
            qualifier = exp.to_identifier(sources[0].alias_or_name)
            for col in having.find_all(exp.Column):
                if not col.table and col.find_ancestor(exp.AggFunc):
                    col.set("table", qualifier)
        for t in tree.find_all(exp.Table):
            if t.db == "governed":
                t.set("db", exp.to_identifier(self.dataset))
                t.set("catalog", exp.to_identifier(self.project))
        return tree.sql(dialect="bigquery")

    def run(self, sql: str) -> QueryResult:
        bq_sql = self._to_bigquery(sql)
        dry = self.client.query(bq_sql, job_config=self.bq.QueryJobConfig(dry_run=True, use_query_cache=False))
        estimated = int(dry.total_bytes_processed or 0)
        if estimated > self.bytes_cap:
            raise BytesCapExceeded(estimated, self.bytes_cap)
        job = self.client.query(bq_sql, job_config=self.bq.QueryJobConfig(
            maximum_bytes_billed=self.bytes_cap, job_timeout_ms=int(self.timeout_s * 1000)))
        try:
            rows = job.result(timeout=self.timeout_s)
        except Exception as e:
            if "timeout" in str(e).lower() or "deadline" in str(e).lower():
                job.cancel()
                raise QueryTimeout(f"query exceeded {self.timeout_s}s") from e
            raise
        columns = [f.name for f in rows.schema]
        return QueryResult(columns, [list(r.values()) for r in rows], bytes_scanned=job.total_bytes_processed)

    def governed_columns(self) -> dict[str, list[tuple[str, str]]]:
        sql = (f"SELECT table_name, column_name, data_type FROM `{self.project}.{self.dataset}`.INFORMATION_SCHEMA.COLUMNS "
               "ORDER BY table_name, ordinal_position")
        cols: dict[str, list[tuple[str, str]]] = {}
        for r in self.client.query(sql).result():
            cols.setdefault(r.table_name, []).append((r.column_name, r.data_type))
        return cols

    def data_complete_through(self) -> date:
        sql = f"SELECT data_complete_through FROM `{self.project}.{self.dataset}`.gov_data_freshness"
        return next(iter(self.client.query(sql).result()))[0]
