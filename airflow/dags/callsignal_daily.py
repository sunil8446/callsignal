"""CallSignal daily pipeline (Cloud Composer / Airflow 2.x compatible).

    export (synthetic stand-in)  ->  GCS raw/<table>/dt=<ds>/
    sensors: wait for every file of the day
    load: GCS -> BigQuery raw.<table>$<ds_nodash>  (WRITE_TRUNCATE on the partition = idempotent)
    checks: raw volume sanity
    dbt build --target bigquery  (staging dedupes late/duplicate rows across partitions)
    checks: governed freshness reaches <ds>, reconciliation is covered by dbt tests

Configuration comes from Airflow Variables (set once per environment):
    callsignal_project, callsignal_raw_bucket, callsignal_location (default US),
    callsignal_repo_dir (where this repo is synced, default /home/airflow/gcs/dags/callsignal)
"""

from __future__ import annotations

from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.providers.google.cloud.operators.bigquery import BigQueryCheckOperator
from airflow.providers.google.cloud.sensors.gcs import GCSObjectExistenceSensor
from airflow.providers.google.cloud.transfers.gcs_to_bigquery import GCSToBigQueryOperator
from airflow.utils.task_group import TaskGroup

PARTITIONED_TABLES = ["interactions", "schedules", "agent_states", "forecasts"]
COLUMNS = {
    "interactions": ["segment_id", "interaction_id", "segment_seq", "agent_id", "queue", "call_reason", "start_ts",
                     "answer_ts", "end_ts", "hold_seconds", "acw_seconds", "abandoned", "transferred", "ingested_at"],
    "schedules": ["agent_id", "schedule_date", "interval_start", "planned_state", "scheduled_seconds"],
    "agent_states": ["agent_id", "interval_start", "actual_state", "seconds_in_scheduled_state"],
    "forecasts": ["queue", "interval_start", "forecast_offered", "forecast_aht_seconds", "forecast_created_at"],
    "agents": ["agent_id", "site", "hire_date", "primary_queue", "skills"],
}


def var(name: str, default: str | None = None) -> str:
    # Templated lookups keep DAG parsing free of metadata-DB calls (Composer best practice).
    return "{{ var.value.get('" + name + "', '" + (default or "") + "') }}"


PROJECT = var("callsignal_project")
BUCKET = var("callsignal_raw_bucket")
LOCATION = var("callsignal_location", "us-central1")
REPO = var("callsignal_repo_dir", "/home/airflow/gcs/dags/callsignal")


def string_schema(table: str) -> list[dict]:
    """Raw is loaded as all-STRING, exactly like the local DuckDB path; staging does typing."""
    return [{"name": c, "type": "STRING", "mode": "NULLABLE"} for c in COLUMNS[table]]


default_args = {
    "owner": "workforce-analytics",
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(hours=1),
    "depends_on_past": False,
}

with DAG(
    dag_id="callsignal_daily",
    description="Load the daily contact-center export and rebuild governed metrics",
    start_date=datetime(2026, 8, 4),
    schedule="0 3 * * *",          # 03:00 UTC: after the 01:00 upstream export
    catchup=False,
    max_active_runs=1,
    default_args=default_args,
    tags=["callsignal"],
    doc_md=__doc__,
) as dag:
    # Stand-in for the upstream telephony/WFM export. Deterministic, so retries rewrite identical files.
    export = BashOperator(
        task_id="export_daily_files",
        bash_command=(
            f"cd {REPO} && python -m generator.generate --daily {{{{ ds }}}} --out /tmp/callsignal_export && "
            f"gsutil -m -q cp -r /tmp/callsignal_export/* gs://{BUCKET}/raw/ && rm -rf /tmp/callsignal_export"
        ),
    )

    with TaskGroup("wait_for_files") as wait:
        for t in PARTITIONED_TABLES:
            GCSObjectExistenceSensor(
                task_id=f"{t}_file",
                bucket=BUCKET,
                object=f"raw/{t}/dt={{{{ ds }}}}/{t}.csv",
                mode="reschedule",
                poke_interval=600,
                timeout=6 * 3600,
            )

    with TaskGroup("load_raw") as load:
        for t in PARTITIONED_TABLES:
            GCSToBigQueryOperator(
                task_id=t,
                bucket=BUCKET,
                source_objects=[f"raw/{t}/dt={{{{ ds }}}}/{t}.csv"],
                destination_project_dataset_table=f"{PROJECT}.raw.{t}${{{{ ds_nodash }}}}",
                schema_fields=string_schema(t),
                source_format="CSV",
                skip_leading_rows=1,
                allow_quoted_newlines=True,
                time_partitioning={"type": "DAY"},       # ingestion-time partition per export day
                write_disposition="WRITE_TRUNCATE",       # replaces only this partition: safe to rerun
                create_disposition="CREATE_IF_NEEDED",
                location=LOCATION,
            )
        GCSToBigQueryOperator(
            task_id="agents",
            bucket=BUCKET,
            source_objects=["raw/agents/agents.csv"],
            destination_project_dataset_table=f"{PROJECT}.raw.agents",
            schema_fields=string_schema("agents"),
            source_format="CSV",
            skip_leading_rows=1,
            write_disposition="WRITE_TRUNCATE",           # dimension snapshot
            location=LOCATION,
        )

    raw_volume_check = BigQueryCheckOperator(
        task_id="raw_volume_check",
        sql=f"""
            SELECT COUNT(*) > 500
            FROM `{PROJECT}.raw.interactions`
            WHERE _PARTITIONDATE = DATE '{{{{ ds }}}}'
        """,
        use_legacy_sql=False,
        location=LOCATION,
    )

    dbt_build = BashOperator(
        task_id="dbt_build",
        bash_command=f"cd {REPO}/dbt && dbt build --target bigquery --profiles-dir . --fail-fast",
        env={"DBT_TARGET": "bigquery", "GCP_PROJECT_ID": PROJECT, "BQ_LOCATION": LOCATION, "DBT_BQ_DATASET": "marts"},
        append_env=True,
        retries=1,
    )

    freshness_check = BigQueryCheckOperator(
        task_id="governed_freshness_check",
        sql=f"""
            SELECT data_complete_through >= DATE '{{{{ ds }}}}'
            FROM `{PROJECT}.governed.gov_data_freshness`
        """,
        use_legacy_sql=False,
        location=LOCATION,
    )

    export >> wait >> load >> raw_volume_check >> dbt_build >> freshness_check
