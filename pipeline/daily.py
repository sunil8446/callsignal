"""Daily pipeline for a Cloud Run Job (the free-tier replacement for Cloud Composer).

Same steps as airflow/dags/callsignal_daily.py, as one idempotent container run:

    export (synthetic) -> GCS raw/<table>/dt=<day>/ -> BigQuery raw.<table>$<day> (WRITE_TRUNCATE)
    -> raw volume check -> dbt build --target bigquery -> governed freshness check

    python -m pipeline.daily                                   # yesterday (UTC)
    python -m pipeline.daily --date 2026-10-06                 # one day (safe to rerun)
    python -m pipeline.daily --backfill 2026-08-03 2026-10-31  # initial load, dbt once at the end

Configuration: GCP_PROJECT_ID, CALLSIGNAL_RAW_BUCKET, BQ_LOCATION (default us-central1).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARTITIONED = ["interactions", "schedules", "agent_states", "forecasts"]
COLUMNS = {
    "interactions": ["segment_id", "interaction_id", "segment_seq", "agent_id", "queue", "call_reason", "start_ts",
                     "answer_ts", "end_ts", "hold_seconds", "acw_seconds", "abandoned", "transferred", "ingested_at"],
    "schedules": ["agent_id", "schedule_date", "interval_start", "planned_state", "scheduled_seconds"],
    "agent_states": ["agent_id", "interval_start", "actual_state", "seconds_in_scheduled_state"],
    "forecasts": ["queue", "interval_start", "forecast_offered", "forecast_aht_seconds", "forecast_created_at"],
    "agents": ["agent_id", "site", "hire_date", "primary_queue", "skills"],
}
MIN_DAILY_SEGMENTS = 500


def log(msg: str) -> None:
    print(f"{datetime.now(UTC):%H:%M:%S} {msg}", flush=True)


class Pipeline:
    def __init__(self, project: str, bucket: str, location: str):
        from google.cloud import bigquery, storage

        self.bq_mod = bigquery
        self.bq = bigquery.Client(project=project, location=location)
        self.gcs = storage.Client(project=project).bucket(bucket)
        self.project, self.location = project, location

    def _schema(self, table: str):
        return [self.bq_mod.SchemaField(c, "STRING") for c in COLUMNS[table]]

    def load_late_tail(self, d: date) -> int:
        """Load only the late arrivals for d-1 into partition d (after a backfill ending on d-1)."""
        from generator.generate import run_daily

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            counts = run_daily(d, out, seed=42, late_only=True)
            blob = f"raw/interactions/dt={d.isoformat()}/interactions.csv"
            self.gcs.blob(blob).upload_from_filename(str(out / "interactions" / f"dt={d.isoformat()}" / "interactions.csv"))
            self._load(f"gs://{self.gcs.name}/{blob}", f"{self.project}.raw.interactions${d:%Y%m%d}", "interactions",
                       partitioned=True)
        log(f"{d} loaded late tail {counts}")
        return counts["interactions"]

    def export_and_load(self, d: date) -> int:
        from generator.generate import run_daily

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            counts = run_daily(d, out, seed=42)
            for table in PARTITIONED:
                local = out / table / f"dt={d.isoformat()}" / f"{table}.csv"
                blob = f"raw/{table}/dt={d.isoformat()}/{table}.csv"
                self.gcs.blob(blob).upload_from_filename(str(local))
                self._load(f"gs://{self.gcs.name}/{blob}", f"{self.project}.raw.{table}${d:%Y%m%d}", table,
                           partitioned=True)
            self.gcs.blob("raw/agents/agents.csv").upload_from_filename(str(out / "agents" / "agents.csv"))
            self._load(f"gs://{self.gcs.name}/raw/agents/agents.csv", f"{self.project}.raw.agents", "agents",
                       partitioned=False)
        log(f"{d} loaded {counts}")
        return counts["interactions"]

    def _load(self, uri: str, dest: str, table: str, partitioned: bool) -> None:
        cfg = self.bq_mod.LoadJobConfig(
            schema=self._schema(table), source_format="CSV", skip_leading_rows=1, allow_quoted_newlines=True,
            write_disposition="WRITE_TRUNCATE",     # replaces only this day's partition: reruns are safe
            create_disposition="CREATE_IF_NEEDED",
            time_partitioning=self.bq_mod.TimePartitioning(type_="DAY") if partitioned else None,
        )
        self.bq.load_table_from_uri(uri, dest, job_config=cfg).result()

    def check(self, sql: str, what: str) -> None:
        ok = next(iter(self.bq.query(sql).result()))[0]
        if not ok:
            raise SystemExit(f"CHECK FAILED: {what}")
        log(f"check passed: {what}")

    def volume_check(self, d: date) -> None:
        self.check(f"SELECT COUNT(*) >= {MIN_DAILY_SEGMENTS} FROM `{self.project}.raw.interactions` "
                   f"WHERE _PARTITIONDATE = DATE '{d.isoformat()}'", f"raw volume for {d}")

    def dbt_build(self) -> None:
        env = {**os.environ, "DBT_TARGET": "bigquery", "GCP_PROJECT_ID": self.project, "BQ_LOCATION": self.location}
        log("dbt build --target bigquery")
        subprocess.run(["dbt", "build", "--target", "bigquery", "--profiles-dir", ".", "--fail-fast"],
                       cwd=ROOT / "dbt", env=env, check=True)

    def freshness_check(self, d: date) -> None:
        self.check(f"SELECT data_complete_through >= DATE '{d.isoformat()}' "
                   f"FROM `{self.project}.governed.gov_data_freshness`", f"governed data complete through {d}")


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--date", type=date.fromisoformat, default=None)
    p.add_argument("--backfill", nargs=2, type=date.fromisoformat, metavar=("START", "END"))
    p.add_argument("--skip-dbt", action="store_true")
    p.add_argument("--late-tail", type=date.fromisoformat, default=None,
                   help="only load the late arrivals for this day (into the next day's partition), then dbt")
    a = p.parse_args(argv)
    project = os.environ.get("GCP_PROJECT_ID") or sys.exit("GCP_PROJECT_ID is required")
    bucket = os.environ.get("CALLSIGNAL_RAW_BUCKET") or f"{project}-callsignal-raw"
    pipe = Pipeline(project, bucket, os.environ.get("BQ_LOCATION", "us-central1"))

    if a.late_tail:
        pipe.load_late_tail(a.late_tail + timedelta(days=1))
        if not a.skip_dbt:
            pipe.dbt_build()
            pipe.freshness_check(a.late_tail)
        log("pipeline finished")
        return
    if a.backfill:
        start, end = a.backfill
        days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    else:
        days = [a.date or (datetime.now(UTC).date() - timedelta(days=1))]
    for d in days:
        pipe.export_and_load(d)
        pipe.volume_check(d)
    if a.backfill:
        # The last day's late arrivals land in the next day's file; load them too so the
        # final day is complete (same as the local generator's trailing file).
        pipe.load_late_tail(days[-1] + timedelta(days=1))
    if not a.skip_dbt:
        pipe.dbt_build()
        pipe.freshness_check(days[-1])
    log("pipeline finished")


if __name__ == "__main__":
    main()
