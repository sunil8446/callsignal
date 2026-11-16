# CallSignal API for Cloud Run (BigQuery warehouse). Local dev uses DuckDB instead.
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY --from=ghcr.io/astral-sh/uv:0.8.15 /uv /usr/local/bin/uv
WORKDIR /srv

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-default-groups --no-install-project

COPY app/ app/
COPY rootcause/ rootcause/
COPY agent/ agent/
COPY evals/__init__.py evals/providers.py evals/run_rootcause_eval.py evals/golden_questions.yml evals/adversarial.yml evals/pricing.yml evals/
COPY evals/reports/ evals/reports/
COPY generator/__init__.py generator/config.py generator/anomaly_manifest.json generator/
COPY metrics.yml ./
COPY dbt/models/governed/_governed.yml dbt/models/governed/_governed.yml

RUN useradd --uid 10001 --no-create-home app && mkdir -p /tmp/callsignal && chown app /tmp/callsignal
USER app
ENV CALLSIGNAL_WAREHOUSE_KIND=bigquery \
    CALLSIGNAL_LOGS_DATASET=logs \
    PORT=8080
EXPOSE 8080
CMD ["sh", "-c", "exec /srv/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
