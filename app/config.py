from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Settings:
    warehouse_path: Path = field(default_factory=lambda: Path(os.getenv("CALLSIGNAL_WAREHOUSE", ROOT / "data" / "callsignal.duckdb")))
    log_db_path: Path = field(default_factory=lambda: Path(os.getenv("CALLSIGNAL_LOG_DB", ROOT / "data" / "assistant_logs.duckdb")))
    agent_db_path: Path = field(default_factory=lambda: Path(os.getenv("CALLSIGNAL_AGENT_DB", ROOT / "data" / "agent.duckdb")))
    outbox_path: Path = field(default_factory=lambda: Path(os.getenv("CALLSIGNAL_OUTBOX", ROOT / "data" / "outbox")))
    metrics_path: Path = ROOT / "metrics.yml"
    governed_yml: Path = ROOT / "dbt" / "models" / "governed" / "_governed.yml"
    examples_path: Path = ROOT / "app" / "examples.yml"
    llm_provider: str = field(default_factory=lambda: os.getenv("CALLSIGNAL_LLM", "gemini"))
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"))
    today_override: str | None = field(default_factory=lambda: os.getenv("CALLSIGNAL_TODAY"))
    warehouse_kind: str = field(default_factory=lambda: os.getenv("CALLSIGNAL_WAREHOUSE_KIND", "duckdb"))  # duckdb | bigquery
    gcp_project: str | None = field(default_factory=lambda: os.getenv("GCP_PROJECT_ID"))
    bq_location: str = field(default_factory=lambda: os.getenv("BQ_LOCATION", "us-central1"))
    logs_dataset: str = field(default_factory=lambda: os.getenv("CALLSIGNAL_LOGS_DATASET", "logs"))
    bytes_cap: int = int(os.getenv("CALLSIGNAL_BYTES_CAP", str(200 * 1024**2)))
    max_rows: int = int(os.getenv("CALLSIGNAL_MAX_ROWS", "1000"))
    query_timeout_s: float = float(os.getenv("CALLSIGNAL_QUERY_TIMEOUT_S", "10"))
    rate_limit_per_minute: int = int(os.getenv("CALLSIGNAL_RATE_LIMIT_PER_MIN", "20"))
