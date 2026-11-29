from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Asset, Param, task
from clickhouse_client import get_clickhouse_client
from cosmos import DbtTaskGroup, ExecutionConfig, ProfileConfig, ProjectConfig, RenderConfig
from cosmos.constants import LoadMode, TestBehavior
from dag_docs import load_dag_docs
from dag_tasks import log_run, wait_for_previous_run
from sql_loader import read_sql

DBT_BIN = os.environ["DBT_BIN"]
DBT_PROJECT_DIR = Path(os.environ["DBT_PROJECT_DIR"])
DBT_TARGET = os.environ["DBT_TARGET"]
SCHEDULE = os.environ["FLEET_TRANSFORM_SCHEDULE"]

CLICKHOUSE_RAW_EVENTS = Asset(
    name=os.environ["FLEET_RAW_EVENTS_ASSET_NAME"],
    uri=os.environ["FLEET_RAW_EVENTS_ASSET_URI"],
)
CLICKHOUSE_DBT_MARTS = Asset(
    name=os.environ["FLEET_DBT_MARTS_ASSET_NAME"],
    uri=os.environ["FLEET_DBT_MARTS_ASSET_URI"],
)

DOCS = load_dag_docs("fleet_dbt_transform")

DEFAULT_ARGS = {
    "owner": "data-platform",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "retry_exponential_backoff": True,
}


@task.short_circuit(task_id="check_for_new_data", inlets=[CLICKHOUSE_RAW_EVENTS])
def check_for_new_data(**context: Any) -> bool:
    """Decide whether this scheduled run has anything to transform.

    The run continues when the ``force`` param is set, or when the ingest DAG has loaded files
    since the start of the last successful transform. Otherwise every downstream task, including
    ``log_run`` and ``end``, is skipped, so no marts asset event is emitted.

    Args:
        **context: Airflow task context; ``params["force"]`` is read from it.

    Returns:
        ``True`` to run dbt, ``False`` to skip the rest of the run.
    """
    if context["params"].get("force"):
        return True
    with get_clickhouse_client() as client:
        for statement in read_sql("run_log/create.sql"):
            client.command(statement)
        new_files = int(client.command(read_sql("fleet_dbt_transform/new_files_since_last_success.sql")[0]))
    return new_files > 0


@task(task_id="drop_stale_dbt_intermediate")
def drop_stale_dbt_intermediate() -> list[str]:
    """Clear temp relations an interrupted earlier run left behind."""
    with get_clickhouse_client() as client:
        rows = client.query(read_sql("fleet_dbt_transform/list_intermediate.sql")[0]).result_rows
        for name, kind in rows:
            for statement in read_sql("common/drop_table.sql", KIND=str(kind), TABLE=str(name)):
                client.command(statement)
    return [str(name) for name, _ in rows]


with DAG(
    dag_id="fleet_dbt_transform",
    description=DOCS.description,
    schedule=SCHEDULE,
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    dagrun_timeout=timedelta(minutes=30),
    tags=["dbt", "clickhouse", "cosmos"],
    doc_md=DOCS.doc_md,
    params={
        "force": Param(False, type="boolean", description="Run dbt even if no new files were loaded."),
    },
):
    dbt = DbtTaskGroup(
        group_id="dbt",
        project_config=ProjectConfig(dbt_project_path=DBT_PROJECT_DIR),
        profile_config=ProfileConfig(
            profile_name="fleet_clickhouse",
            target_name=DBT_TARGET,
            profiles_yml_filepath=DBT_PROJECT_DIR / "profiles.yml",
        ),
        execution_config=ExecutionConfig(dbt_executable_path=DBT_BIN),
        render_config=RenderConfig(
            load_method=LoadMode.DBT_LS,
            select=["tag:seeds", "tag:staging", "tag:intermediate", "tag:marts"],
            test_behavior=TestBehavior.AFTER_ALL,
        ),
        operator_args={"install_deps": False},
    )

    start = EmptyOperator(task_id="start")
    end = EmptyOperator(task_id="end", outlets=[CLICKHOUSE_DBT_MARTS])

    (
        start
        >> wait_for_previous_run()
        >> check_for_new_data()
        >> drop_stale_dbt_intermediate()
        >> dbt
        >> log_run()
        >> end
    )
