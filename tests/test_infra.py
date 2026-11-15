"""Keep infra definitions in sync with the code."""
import json
from dataclasses import fields
from pathlib import Path

from app.logstore import LogRecord

ROOT = Path(__file__).resolve().parents[1]


def test_bigquery_log_schema_matches_logrecord():
    schema = json.loads((ROOT / "terraform" / "schemas" / "assistant_logs.json").read_text())
    assert [c["name"] for c in schema] == [f.name for f in fields(LogRecord)]


def test_dockerfile_copies_runtime_packages():
    df = (ROOT / "Dockerfile").read_text()
    for path in ("app/", "rootcause/", "metrics.yml", "dbt/models/governed/_governed.yml"):
        assert path in df


def test_bigquery_transpile_keeps_duckdb_dayofweek():
    from app.executor import BigQueryExecutor

    b = object.__new__(BigQueryExecutor)
    b.project, b.dataset = "p", "governed"
    sql = b._to_bigquery("SELECT date - CAST(dayofweek(date) AS INTEGER) AS w FROM governed.gov_queue_daily")
    assert "(EXTRACT(DAYOFWEEK FROM date) - 1)" in sql and "p.governed.gov_queue_daily" in sql
