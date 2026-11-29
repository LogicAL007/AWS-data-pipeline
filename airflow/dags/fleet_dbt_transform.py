import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, Asset, task
from airflow.sdk.exceptions import AirflowFailException
from airflow.task.trigger_rule import TriggerRule
from airflow_api_client import AirflowApiClient
from clickhouse_client import get_clickhouse_client
from cosmos import DbtTaskGroup, ExecutionConfig, ProfileConfig, ProjectConfig, RenderConfig
from cosmos.constants import LoadMode, TestBehavior
from dag_docs import load_dag_docs
from run_log import build_run_row

DBT_BIN = os.environ["DBT_BIN"]
DBT_PROJECT_DIR = Path(os.environ["DBT_PROJECT_DIR"])
SQL_DIR = Path(os.environ["FLEET_SQL_DIR"])
DBT_TARGET = os.environ["DBT_TARGET"]

CLICKHOUSE_RAW_EVENTS = Asset(
    name=os.environ["FLEET_RAW_EVENTS_ASSET_NAME"],
    uri=os.environ["FLEET_RAW_EVENTS_ASSET_URI"],
)

DOCS = load_dag_docs("fleet_dbt_transform")  # include/docs/fleet_dbt_transform.md

DEFAULT_ARGS = {
    "owner": "Ayomidemtsh@gmail.com",
    "retries": 2,
    "retry_delay": timedelta(minutes=1),
    "retry_exponential_backoff": True,
}


def read_sql(name: str, **placeholders: str) -> list[str]:
    """Load include/sql/clickhouse/<name>, fill {{PLACEHOLDERS}}, split into statements."""
    text = (SQL_DIR / name).read_text(encoding="utf-8")
    for key, value in placeholders.items():
        text = text.replace("{{" + key + "}}", value)
    statements, current = [], []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("--"):
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            statements.append("\n".join(current).rstrip().rstrip(";"))
            current = []
    if current:
        statements.append("\n".join(current))
    return statements


@task.sensor(task_id="wait_for_previous_run", poke_interval=30, timeout=60 * 60, mode="reschedule")
def wait_for_previous_run(**context: Any) -> bool:
    """Block until the previous run of this DAG has finished, whatever its outcome."""
    previous = context["ti"].get_previous_dagrun()
    if previous is None:
        return True
    return str(getattr(previous, "state", "")).lower().rsplit(".", 1)[-1] not in {"queued", "running"}


@task(task_id="drop_stale_dbt_intermediate")
def drop_stale_dbt_intermediate() -> list[str]:
    """Clear temp relations an interrupted earlier run left behind."""
    with get_clickhouse_client() as client:
        rows = client.query(read_sql("fleet_dbt_transform/list_intermediate.sql")[0]).result_rows
        for name, kind in rows:
            for statement in read_sql("common/drop_table.sql", KIND=str(kind), TABLE=str(name)):
                client.command(statement)
    return [str(name) for name, _ in rows]


@task(task_id="log_run", trigger_rule=TriggerRule.ALL_DONE, retries=1)
def log_run(**context: Any) -> dict[str, Any]:
    """Save one row for this DAG run (Airflow REST API) to ClickHouse; fail if any task failed."""
    dag_id, run_id = context["dag"].dag_id, context["run_id"]
    with AirflowApiClient.from_env() as api:
        dag_run = api.get_dag_run(dag_id, run_id)
        task_instances = api.get_task_instances(dag_id, run_id)
    # this task and `end` have not finished yet
    row = build_run_row(dag_run, task_instances, exclude={context["ti"].task_id, "end"})

    with get_clickhouse_client() as client:
        for statement in read_sql("run_log/create.sql"):
            client.command(statement)
        client.command(read_sql("run_log/insert.sql")[0], parameters=row)
    if row["failed_tasks"]:
        raise AirflowFailException(f"Run failed in: {', '.join(row['failed_tasks'])}")
    return row


with DAG(
    dag_id="fleet_dbt_transform",
    description=DOCS.description,
    schedule=[CLICKHOUSE_RAW_EVENTS],
    start_date=datetime(2026, 1, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    dagrun_timeout=timedelta(minutes=30),
    tags=["dbt", "clickhouse", "cosmos"],
    doc_md=DOCS.doc_md,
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
    end = EmptyOperator(task_id="end")

    start >> wait_for_previous_run() >> drop_stale_dbt_intermediate() >> dbt >> log_run() >> end
