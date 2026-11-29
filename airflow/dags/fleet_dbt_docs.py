from __future__ import annotations

import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Asset, task
from dag_docs import load_dag_docs
from dag_tasks import log_run, wait_for_previous_run

DBT_BIN = os.environ["DBT_BIN"]
DBT_PROJECT_DIR = Path(os.environ["DBT_PROJECT_DIR"])
DBT_TARGET = os.environ["DBT_TARGET"]
DBT_DOCS_OUT_DIR = Path(os.environ["DBT_DOCS_OUT_DIR"])

CLICKHOUSE_DBT_MARTS = Asset(
    name=os.environ["FLEET_DBT_MARTS_ASSET_NAME"],
    uri=os.environ["FLEET_DBT_MARTS_ASSET_URI"],
)

DOCS = load_dag_docs("fleet_dbt_docs")

DEFAULT_ARGS = {
    "owner": "data-platform",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "retry_exponential_backoff": True,
}


@task(task_id="generate_dbt_docs", execution_timeout=timedelta(minutes=5))
def generate_dbt_docs() -> str:
    """Build self-contained static dbt Docs catalog + lineage site and atomically publish it."""
    target_path = Path("/tmp/dbt-docs")
    log_path = Path("/tmp/dbt-docs-logs")
    result = subprocess.run(
        [
            DBT_BIN,
            "docs",
            "generate",
            "--static",
            "--project-dir",
            str(DBT_PROJECT_DIR),
            "--profiles-dir",
            str(DBT_PROJECT_DIR),
            "--target",
            DBT_TARGET,
            "--target-path",
            str(target_path),
            "--log-path",
            str(log_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"dbt docs generate failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    DBT_DOCS_OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp_dest = DBT_DOCS_OUT_DIR / ".index.html.tmp"
    final_dest = DBT_DOCS_OUT_DIR / "index.html"
    shutil.copyfile(target_path / "static_index.html", tmp_dest)
    tmp_dest.replace(final_dest)
    return str(final_dest)


with DAG(
    dag_id="fleet_dbt_docs",
    description=DOCS.description,
    schedule=[CLICKHOUSE_DBT_MARTS],
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    dagrun_timeout=timedelta(minutes=15),
    tags=["dbt", "docs", "catalog"],
    doc_md=DOCS.doc_md,
):
    start = EmptyOperator(task_id="start")
    end = EmptyOperator(task_id="end")

    start >> wait_for_previous_run() >> generate_dbt_docs() >> log_run() >> end
