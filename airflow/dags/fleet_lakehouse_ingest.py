from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Asset, task
from airflow.sdk.exceptions import AirflowSkipException
from clickhouse_client import get_clickhouse_client  # airflow/plugins
from dag_docs import load_dag_docs
from dag_tasks import log_run, wait_for_previous_run
from sql_loader import read_sql

SCHEDULE = os.environ["FLEET_INGEST_SCHEDULE"]
CLICKHOUSE_RAW_EVENTS = Asset(
    name=os.environ["FLEET_RAW_EVENTS_ASSET_NAME"],
    uri=os.environ["FLEET_RAW_EVENTS_ASSET_URI"],
)
DOCS = load_dag_docs("fleet_lakehouse_ingest")

DEFAULT_ARGS = {
    "owner": "data-platform",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "retry_exponential_backoff": True,
}


def stage_table_name(run_id: str) -> str:
    """Deterministic, identifier-safe staging table per run (Airflow run ids contain ':' '+')."""
    return "lakehouse_ingest_stage_" + hashlib.sha1(run_id.encode("utf-8")).hexdigest()[:16]


def recent_dt_glob(now: datetime | None = None, days_back: int = 1) -> str:
    """Event-date partitions to scan: yesterday and today (UTC)."""
    today = (now or datetime.now(UTC)).date()
    return "{" + ",".join((today - timedelta(days=i)).isoformat() for i in range(days_back, -1, -1)) + "}"


def ingest_placeholders(run_id: str) -> dict[str, str]:
    """Values for the {{...}} placeholders in fleet_ingester/01_stage.sql & fleet_ingester/02_load.sql."""
    endpoint = os.environ.get("CLICKHOUSE_S3_ENDPOINT", "").strip()
    bucket, region = os.environ["S3_LAKEHOUSE_BUCKET"], os.environ["AWS_REGION"]
    # As seen from the ClickHouse server: LocalStack path-style locally, virtual-hosted in AWS
    base = f"{endpoint.rstrip('/')}/{bucket}" if endpoint else f"https://{bucket}.s3.{region}.amazonaws.com"
    key, secret = os.environ.get("CLICKHOUSE_S3_ACCESS_KEY", ""), os.environ.get("CLICKHOUSE_S3_SECRET_KEY", "")
    return {
        "STAGE_TABLE": stage_table_name(run_id),
        "SILVER_URL": f"{base}/silver/telemetry",
        "QUARANTINE_URL": f"{base}/quarantine/telemetry",
        "S3_AUTH": f", '{key}', '{secret}'" if key and secret else "",  # blank in AWS: instance role
        "DT_GLOB": recent_dt_glob(),
        "RUN_ID": run_id,
    }


@task(task_id="drop_stale_staging_tables")
def drop_stale_staging_tables() -> list[str]:
    """Drop staging tables left by crashed runs (safe: runs are serialised)."""
    with get_clickhouse_client() as client:
        names = [str(r[0]) for r in client.query(read_sql("fleet_ingester/list_stage_tables.sql")[0]).result_rows]
        for name in names:
            for statement in read_sql("common/drop_table.sql", KIND="TABLE", TABLE=name):
                client.command(statement)
    return names


@task(task_id="stage_new_files", execution_timeout=timedelta(minutes=5))
def stage_new_files(**context: Any) -> dict[str, int]:
    """Snapshot not-yet-loaded files into this run's staging table; skip when nothing is new."""
    run_id = context["run_id"]
    values = ingest_placeholders(run_id)
    with get_clickhouse_client() as client:
        for statement in read_sql("fleet_ingester/01_stage.sql", **values):
            client.command(statement)
        staged = {str(layer): int(n) for layer, n in client.query(read_sql("fleet_ingester/count_staged.sql", **values)[0]).result_rows}
    if not staged:
        raise AirflowSkipException("No new Silver/Quarantine files")
    return staged


@task(task_id="load_staged_files", outlets=[CLICKHOUSE_RAW_EVENTS], execution_timeout=timedelta(minutes=10))
def load_staged_files(**context: Any) -> dict[str, int]:
    """Load exactly the staged files and record them; a retried load is a no-op."""
    run_id = context["run_id"]
    values = ingest_placeholders(run_id)
    with get_clickhouse_client() as client:
        for statement in read_sql("fleet_ingester/02_load.sql", **values):
            client.command(statement)
        rows = client.query(read_sql("fleet_ingester/count_loaded.sql", **values)[0]).result_rows
    return {str(layer): int(n) for layer, n in rows}


with DAG(
    dag_id="fleet_lakehouse_ingest",
    description=DOCS.description,
    schedule=SCHEDULE,
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    dagrun_timeout=timedelta(minutes=20),
    tags=["lakehouse", "clickhouse"],
    doc_md=DOCS.doc_md,
):
    start = EmptyOperator(task_id="start")
    end = EmptyOperator(task_id="end")

    (
        start
        >> wait_for_previous_run()
        >> drop_stale_staging_tables()
        >> stage_new_files()
        >> load_staged_files()
        >> log_run()
        >> end
    )
