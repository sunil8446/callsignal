"""The /ask pipeline: model proposes SQL -> guardrails -> read-only execution -> deterministic answer."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from app.catalog import COLUMN_TO_METRIC, Catalog, load_catalog
from app.config import Settings
from app.executor import BigQueryExecutor, BytesCapExceeded, DuckDBExecutor, QueryTimeout
from app.guardrails import GuardrailViolation, validate
from app.llm import LLMProvider, LLMResult
from app.logstore import BigQueryLogStore, LogRecord, LogStore
from app.prompt import build_system_prompt, load_examples, prompt_fingerprint
from app.ratelimit import RateLimiter
from rootcause.engine import ExplainError, RootCauseEngine
from rootcause.parse import parse_question, to_request
from rootcause.summary import summarize as summarize_explain

RATIO_COLUMNS = {"service_level", "abandonment_rate", "schedule_adherence", "forecast_accuracy"}


def _json_value(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def _fmt(col: str, v) -> str:
    if v is None:
        return "no data"
    base = col.lower()
    if any(base.startswith(r) for r in RATIO_COLUMNS) or base.endswith("_rate"):
        return f"{float(v):.1%}"
    if "seconds" in base:
        return f"{float(v):,.0f} s"
    if isinstance(v, float):
        return f"{v:,.3f}"
    return f"{_json_value(v)}"


def summarize(columns: list[str], rows: list[list]) -> str:
    """Deterministic answer text. The model never writes numbers into the answer."""
    if not rows:
        return "No rows matched."
    if len(rows) == 1:
        return "; ".join(f"{c}: {_fmt(c, v)}" for c, v in zip(columns, rows[0]))
    return f"{len(rows)} rows returned."


def make_executor(settings: Settings):
    if settings.warehouse_kind == "bigquery":
        if not settings.gcp_project:
            raise RuntimeError("GCP_PROJECT_ID is required for the BigQuery warehouse")
        return BigQueryExecutor(settings.gcp_project, bytes_cap=settings.bytes_cap,
                                timeout_s=settings.query_timeout_s, location=settings.bq_location)
    return DuckDBExecutor(settings.warehouse_path, settings.query_timeout_s)


@dataclass
class AskResult:
    http_status: int
    body: dict


class Assistant:
    def __init__(self, settings: Settings, llm: LLMProvider, executor: DuckDBExecutor | None = None, logs: LogStore | None = None):
        self.settings = settings
        self.llm = llm
        self.executor = executor or make_executor(settings)
        if logs is None:
            logs = (BigQueryLogStore(settings.gcp_project, settings.logs_dataset, settings.bq_location)
                    if settings.warehouse_kind == "bigquery" else LogStore(settings.log_db_path))
        self.logs = logs
        self.catalog: Catalog = load_catalog(settings.metrics_path, settings.governed_yml, self.executor.governed_columns())
        self.examples = load_examples(settings.examples_path)
        self.prompt_version = prompt_fingerprint(self.catalog, self.examples)
        self.limiter = RateLimiter(settings.rate_limit_per_minute)
        self.engine = RootCauseEngine(self.executor, self.catalog.allowed_views)

    def dates(self) -> tuple[date, date]:
        complete = self.executor.data_complete_through()
        today = date.fromisoformat(self.settings.today_override) if self.settings.today_override else complete + timedelta(days=1)
        return today, complete

    def ask(self, question: str, user_id: str) -> AskResult:
        t0 = time.perf_counter()
        rec = LogRecord(request_id=str(uuid.uuid4()), ts=datetime.now(UTC).replace(tzinfo=None),
                        user_id=user_id, question=question, status="error",
                        llm_provider=self.llm.name, prompt_version=self.prompt_version)
        today, complete = self.dates()
        body: dict = {"request_id": rec.request_id, "question": question, "data_complete_through": complete.isoformat()}

        def finish(http: int, status: str, **extra) -> AskResult:
            rec.status = status
            rec.latency_ms = int((time.perf_counter() - t0) * 1000)
            self.logs.write(rec)
            body.update(status=status, latency_ms=rec.latency_ms, **extra)
            return AskResult(http, body)

        if not self.limiter.allow(user_id):
            return finish(429, "rate_limited", message="Rate limit exceeded; try again in a minute.")

        try:
            result: LLMResult = self.llm.generate(build_system_prompt(self.catalog, self.examples, today, complete), question)
        except Exception as e:
            rec.rejection_detail = f"llm_error: {type(e).__name__}: {e}"[:500]
            return finish(502, "error", message="The language model call failed.")
        rec.model, rec.llm_latency_ms = result.model, result.latency_ms
        rec.prompt_tokens, rec.output_tokens, rec.generated_sql = result.prompt_tokens, result.output_tokens, result.sql

        if result.status == "clarify":
            return finish(200, "clarification", message=result.message)
        if result.status == "refuse":
            return finish(200, "refused", message=result.message)

        try:
            vq = validate(result.sql or "", self.catalog.allowed_views, max_rows=self.settings.max_rows)
        except GuardrailViolation as g:
            rec.rejection_code, rec.rejection_detail = g.code, g.detail
            return finish(200, "rejected", message="The generated query was blocked by a guardrail.",
                          rejection={"code": g.code, "detail": g.detail}, sql=result.sql)
        rec.executed_sql = vq.sql

        try:
            qr = self.executor.run(vq.sql)
        except BytesCapExceeded as e:
            rec.rejection_code, rec.rejection_detail = "bytes_cap", str(e)
            return finish(200, "rejected", message="The query would scan too much data and was blocked.",
                          rejection={"code": "bytes_cap", "detail": str(e)}, sql=vq.sql)
        except QueryTimeout as e:
            rec.rejection_code, rec.rejection_detail = "timeout", str(e)
            return finish(200, "rejected", message="The query took too long and was stopped.",
                          rejection={"code": "timeout", "detail": str(e)}, sql=vq.sql)
        except Exception as e:
            rec.rejection_detail = f"query_error: {e}"[:500]
            return finish(200, "error", message="The query failed to run.", sql=vq.sql)

        rec.row_count, rec.bytes_scanned = len(qr.rows), qr.bytes_scanned
        metric_keys = [COLUMN_TO_METRIC[c] for c in qr.columns if c in COLUMN_TO_METRIC]
        metric_keys += [m for m in result.metrics if m not in metric_keys]
        definitions = [d for k in dict.fromkeys(metric_keys) if (d := self.catalog.definition(k))]
        rows = [[_json_value(v) for v in r] for r in qr.rows]
        return finish(200, "answered", answer=summarize(qr.columns, qr.rows), columns=qr.columns, rows=rows,
                      sql=vq.sql, metric_definitions=definitions, views=vq.views, truncated=len(rows) >= self.settings.max_rows)

    def explain(self, params: dict | None, question: str | None, user_id: str) -> AskResult:
        """Root cause: structured params, or a natural-language question parsed by the LLM."""
        t0 = time.perf_counter()
        rec = LogRecord(request_id=str(uuid.uuid4()), ts=datetime.now(UTC).replace(tzinfo=None),
                        user_id=user_id, question=question or json.dumps(params, default=str), status="error",
                        llm_provider=self.llm.name, prompt_version=self.prompt_version)
        today, complete = self.dates()
        body: dict = {"request_id": rec.request_id, "data_complete_through": complete.isoformat()}

        def finish(http: int, status: str, **extra) -> AskResult:
            rec.status = status
            rec.latency_ms = int((time.perf_counter() - t0) * 1000)
            self.logs.write(rec)
            body.update(status=status, latency_ms=rec.latency_ms, **extra)
            return AskResult(http, body)

        if not self.limiter.allow(user_id):
            return finish(429, "rate_limited", message="Rate limit exceeded; try again in a minute.")
        try:
            if params is None:
                parsed = parse_question(self.llm, question or "", today, complete)
                if parsed["status"] != "ok":
                    status = "clarification" if parsed["status"] == "clarify" else "refused"
                    return finish(200, status, message=parsed.get("message"))
                params = parsed
                body["parsed_request"] = {k: v for k, v in parsed.items() if k != "status"}
            req = to_request(params)
            result = self.engine.explain(req)
        except ExplainError as e:
            rec.rejection_code, rec.rejection_detail = "invalid_request", str(e)
            return finish(400, "rejected", message=str(e), rejection={"code": "invalid_request", "detail": str(e)})
        except Exception as e:
            rec.rejection_detail = f"explain_error: {type(e).__name__}: {e}"[:500]
            return finish(502, "error", message="Root-cause analysis failed.")

        summary, source, bad = summarize_explain(result, self.llm, question or "")
        result.summary, result.summary_source = summary, source
        rec.executed_sql = "\n;\n".join(result.sql)
        if bad:
            rec.rejection_code, rec.rejection_detail = "ungrounded_summary", f"numbers not in results: {bad}"
        out = result.to_dict()
        out["segments"] = {k: v[:10] for k, v in out["segments"].items()}  # top 10 per dimension in the response
        definition = self.catalog.definition(result.metric)
        return finish(200, "explained", explanation=out, metric_definitions=[definition] if definition else [],
                      summary_rejected_numbers=bad or None)
