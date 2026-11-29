from __future__ import annotations

from typing import Any

from airflow.sdk import task
from airflow.sdk.exceptions import AirflowFailException
from airflow.task.trigger_rule import TriggerRule
from airflow_api_client import AirflowApiClient
from clickhouse_client import get_clickhouse_client
from run_log import build_run_row
from sql_loader import read_sql


@task.sensor(task_id="wait_for_previous_run", poke_interval=30, timeout=60 * 60, mode="reschedule")
def wait_for_previous_run(**context: Any) -> bool:
    """Block until the previous run of this DAG has finished, whatever its outcome."""
    previous = context["ti"].get_previous_dagrun()
    if previous is None:
        return True
    return str(getattr(previous, "state", "")).lower().rsplit(".", 1)[-1] not in {"queued", "running"}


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
