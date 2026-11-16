"""assistant_logs: one row per request. Local DuckDB file; a BigQuery table in the cloud."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path

import duckdb


@dataclass
class LogRecord:
    request_id: str
    ts: datetime
    user_id: str
    question: str
    status: str                      # answered | explained | clarification | refused | rejected | rate_limited | error
    llm_provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    generated_sql: str | None = None
    executed_sql: str | None = None
    rejection_code: str | None = None
    rejection_detail: str | None = None
    row_count: int | None = None
    bytes_scanned: int | None = None
    latency_ms: int | None = None
    llm_latency_ms: int | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    feedback: str | None = None
    feedback_comment: str | None = None


_TYPES = {"str": "VARCHAR", "int": "BIGINT", "datetime": "TIMESTAMP"}


class LogStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.con = duckdb.connect(str(path))
        self.lock = threading.Lock()
        cols = [f"{f.name} {_TYPES[f.type.split(' | ')[0]]}" for f in fields(LogRecord)]
        self.con.execute(f"CREATE TABLE IF NOT EXISTS assistant_logs ({', '.join(cols)}, PRIMARY KEY (request_id))")

    def write(self, rec: LogRecord) -> None:
        d = asdict(rec)
        with self.lock:
            self.con.execute(
                f"INSERT INTO assistant_logs ({', '.join(d)}) VALUES ({', '.join('?' for _ in d)})", list(d.values())
            )

    def set_feedback(self, request_id: str, rating: str, comment: str | None) -> bool:
        with self.lock:
            n = self.con.execute(
                "UPDATE assistant_logs SET feedback = ?, feedback_comment = ? WHERE request_id = ? RETURNING 1",
                [rating, comment, request_id],
            ).fetchall()
        return bool(n)

    def summary(self) -> dict:
        with self.lock:
            total, p50, p95, answered = self.con.execute(
                "SELECT count(*), quantile_cont(latency_ms, 0.5), quantile_cont(latency_ms, 0.95), "
                "count(*) FILTER (WHERE status = 'answered') FROM assistant_logs"
            ).fetchone()
            by_status = dict(self.con.execute("SELECT status, count(*) FROM assistant_logs GROUP BY 1").fetchall())
            rejections = dict(self.con.execute(
                "SELECT rejection_code, count(*) FROM assistant_logs WHERE rejection_code IS NOT NULL GROUP BY 1"
            ).fetchall())
            fb = dict(self.con.execute(
                "SELECT feedback, count(*) FROM assistant_logs WHERE feedback IS NOT NULL GROUP BY 1"
            ).fetchall())
        return {
            "requests": total, "answered": answered,
            "latency_ms": {"p50": p50, "p95": p95},
            "by_status": by_status, "rejections_by_code": rejections, "feedback": fb,
        }

    def dashboard(self, days: int = 30) -> dict:
        from app.dashboard import Dialect, build, local_eval_runs

        def run(sql: str) -> list[dict]:
            with self.lock:
                cur = self.con.execute(sql)
                cols = [c[0] for c in cur.description]
                return [dict(zip(cols, r)) for r in cur.fetchall()]

        return build(run, Dialect("duckdb", "assistant_logs"), days, local_eval_runs())


class BigQueryLogStore:
    """Cloud log store: streaming inserts into <logs>.assistant_logs.

    Feedback goes to an append-only assistant_feedback table (rows still in the
    streaming buffer cannot be UPDATEd); the monitoring views join the two.
    """

    def __init__(self, project: str, dataset: str = "logs", location: str = "us-central1"):
        from google.cloud import bigquery

        self.client = bigquery.Client(project=project, location=location)
        self.logs = f"{project}.{dataset}.assistant_logs"
        self.feedback = f"{project}.{dataset}.assistant_feedback"
        self.dataset = f"{project}.{dataset}"

    def write(self, rec: LogRecord) -> None:
        row = {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in asdict(rec).items()}
        errors = self.client.insert_rows_json(self.logs, [row])
        if errors:
            raise RuntimeError(f"log insert failed: {errors}")

    def set_feedback(self, request_id: str, rating: str, comment: str | None) -> bool:
        from google.cloud import bigquery

        exists = list(self.client.query(
            f"SELECT 1 FROM `{self.logs}` WHERE request_id = @r LIMIT 1",
            job_config=bigquery.QueryJobConfig(query_parameters=[bigquery.ScalarQueryParameter("r", "STRING", request_id)]),
        ).result())
        if not exists:
            return False
        errors = self.client.insert_rows_json(self.feedback, [{
            "request_id": request_id, "ts": datetime.utcnow().isoformat(), "rating": rating, "comment": comment}])
        return not errors

    def summary(self) -> dict:
        q = (f"SELECT count(*) AS n, countif(status = 'answered') AS answered, "
             f"approx_quantiles(latency_ms, 100)[OFFSET(50)] AS p50, approx_quantiles(latency_ms, 100)[OFFSET(95)] AS p95 "
             f"FROM `{self.logs}` WHERE ts >= DATETIME_SUB(CURRENT_DATETIME(), INTERVAL 7 DAY)")
        r = next(iter(self.client.query(q).result()))
        return {"window": "7d", "requests": r.n, "answered": r.answered, "latency_ms": {"p50": r.p50, "p95": r.p95}}

    def dashboard(self, days: int = 30) -> dict:
        from app.dashboard import Dialect, build, merge_eval_runs

        def run(sql: str) -> list[dict]:
            return [dict(r.items()) for r in self.client.query(sql).result()]

        evals = run(f"SELECT run_id, model, prompt_version, execution_accuracy, adversarial_handled_correctly, "
                    f"unsafe_queries_executed FROM `{self.dataset}.eval_runs`")
        return build(run, Dialect("bigquery", f"`{self.logs}`", f"`{self.feedback}`"), days, merge_eval_runs(evals),
                     parallel=True)
