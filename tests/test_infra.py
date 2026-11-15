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
