from __future__ import annotations

import importlib.util
import os
from datetime import UTC, datetime
from itertools import pairwise
from types import ModuleType, SimpleNamespace

import pytest
from airflow.models import DagBag

DAGS_DIR = "/opt/airflow/dags"
EXPECTED = {"fleet_lakehouse_ingest", "fleet_dbt_transform", "fleet_dbt_docs"}
SHAPE = {"wait_for_previous_run", "log_run"}
BOUNDARIES = {
    "fleet_lakehouse_ingest": ("start", "end"),
    "fleet_dbt_transform": ("start", "end"),
    "fleet_dbt_docs": ("start", "end"),
}


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    """Load the DAGs from the DAG folder once per module.

    Returns:
        The parsed DAG bag.
    """
    return DagBag(dag_folder=DAGS_DIR)


def load(name: str) -> ModuleType:
    """Import a DAG file as a module so its helper functions can be tested directly.

    Args:
        name: DAG file name without ``.py``.

    Returns:
        The imported module.
    """
    spec = importlib.util.spec_from_file_location(name, f"{DAGS_DIR}/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_no_import_errors(dagbag: DagBag) -> None:
    """Test that every DAG file imports without errors."""
    assert dagbag.import_errors == {}


def test_only_the_two_pipeline_dags(dagbag: DagBag) -> None:
    """Test that the DAG folder contains exactly the expected pipeline DAGs."""
    assert set(dagbag.dag_ids) == EXPECTED


@pytest.mark.parametrize("dag_id", sorted(EXPECTED))
def test_dag_conventions(dagbag: DagBag, dag_id: str) -> None:
    """Test the conventions every DAG follows: one active run, no catchup, retries, docs and start/end boundaries.

    Args:
        dagbag: Parsed DAGs.
        dag_id: DAG under test.
    """
    dag = dagbag.get_dag(dag_id)
    assert dag.max_active_runs == 1 and dag.catchup is False
    assert dag.tags and dag.doc_md
    assert dag.default_args["owner"] and dag.default_args["retries"] >= 1
    assert set(dag.task_ids) >= SHAPE
    assert not {"log_run_start", "log_run_success", "log_run_failed"} & set(dag.task_ids)
    first = [t.task_id for t in dag.tasks if not t.upstream_task_ids]
    last = [t.task_id for t in dag.tasks if not t.downstream_task_ids]
    assert (first, last) == ([BOUNDARIES[dag_id][0]], [BOUNDARIES[dag_id][1]])
    assert dag.get_task("log_run").trigger_rule == "all_done"


def test_ingest_dag_shape(dagbag: DagBag) -> None:
    """Test the ingest DAG's task order, its asset outlet and its schedule."""
    dag = dagbag.get_dag("fleet_lakehouse_ingest")
    order = ["start", "wait_for_previous_run", "drop_stale_staging_tables", "stage_new_files",
             "load_staged_files", "log_run", "end"]
    for up, down in pairwise(order):
        assert down in dag.get_task(up).downstream_task_ids
    assert "drop_staging_table" not in dag.task_ids
    outlet = dag.get_task("load_staged_files").outlets[0]
    assert (outlet.name, outlet.uri) == (os.environ["FLEET_RAW_EVENTS_ASSET_NAME"], os.environ["FLEET_RAW_EVENTS_ASSET_URI"])
    assert dag.schedule == os.environ["FLEET_INGEST_SCHEDULE"]


def test_dbt_dag_is_rendered_by_cosmos(dagbag: DagBag) -> None:
    """Test that Cosmos renders one task per dbt model and seed, followed by a single test task."""
    dag = dagbag.get_dag("fleet_dbt_transform")
    models = {
        "stg_telemetry_events",
        "int_telemetry_events_flagged", "int_vehicle_daily_activity", "int_route_daily_activity",
        "dim_date", "dim_operator", "dim_vehicle", "dim_route", "fct_vehicle_daily", "fct_route_daily",
        "kpi_route_on_time_daily", "kpi_vehicle_maintenance_risk", "kpi_fleet_daily",
        "okr_key_results", "okr_objective_progress",
    }
    dbt_tasks = {t for t in dag.task_ids if t.startswith("dbt.")} - {"dbt.dbt_test"}
    assert {f"dbt.{m}_run" for m in models} | {"dbt.okr_targets_seed"} == dbt_tasks
    assert "dbt.okr_key_results_run" in dag.get_task("dbt.okr_targets_seed").downstream_task_ids
    assert "dbt.dim_route_run" in dag.get_task("dbt.int_route_daily_activity_run").downstream_task_ids
    upstream = dag.get_task("dbt.dbt_test").upstream_task_ids
    assert {"dbt.kpi_route_on_time_daily_run", "dbt.kpi_vehicle_maintenance_risk_run", "dbt.okr_objective_progress_run"} <= upstream
    assert dag.get_task("dbt.dbt_test").downstream_task_ids == {"log_run"}
    assert "drop_dbt_intermediate" not in dag.task_ids
    assert "log_run" in dag.get_task("end").upstream_task_ids
    outlet = dag.get_task("end").outlets[0]
    assert (outlet.name, outlet.uri) == (os.environ["FLEET_DBT_MARTS_ASSET_NAME"], os.environ["FLEET_DBT_MARTS_ASSET_URI"])
    assert dag.get_task("drop_stale_dbt_intermediate").downstream_task_ids >= {"dbt.stg_telemetry_events_run"}
    order = ["start", "wait_for_previous_run", "check_for_new_data", "drop_stale_dbt_intermediate"]
    for up, down in pairwise(order):
        assert down in dag.get_task(up).downstream_task_ids
    assert dag.schedule == os.environ["FLEET_TRANSFORM_SCHEDULE"]
    assert dag.params["force"] is False
    inlet = dag.get_task("check_for_new_data").inlets[0]
    assert inlet.name == os.environ["FLEET_RAW_EVENTS_ASSET_NAME"]


def test_dbt_docs_dag_shape(dagbag: DagBag) -> None:
    """Test the dbt docs DAG's task order and its asset schedule."""
    dag = dagbag.get_dag("fleet_dbt_docs")
    order = ["start", "wait_for_previous_run", "generate_dbt_docs", "log_run", "end"]
    for up, down in pairwise(order):
        assert down in dag.get_task(up).downstream_task_ids
    assert os.environ["FLEET_DBT_MARTS_ASSET_NAME"] in str(dag.timetable.asset_condition)


@pytest.mark.parametrize("dag_file", ["fleet_lakehouse_ingest", "fleet_dbt_transform", "fleet_dbt_docs"])
def test_wait_for_previous_run_logic(dag_file: str) -> None:
    """Test that the sensor only waits while the previous run is queued or running.

    Args:
        dag_file: DAG file whose ``wait_for_previous_run`` sensor is tested.
    """
    fn = load(dag_file).wait_for_previous_run.function
    ti = lambda prev: SimpleNamespace(get_previous_dagrun=lambda: prev)  # noqa: E731
    assert fn(ti=ti(None)) is True
    assert fn(ti=ti(SimpleNamespace(state="success"))) is True
    assert fn(ti=ti(SimpleNamespace(state="failed"))) is True
    assert fn(ti=ti(SimpleNamespace(state="running"))) is False
    assert fn(ti=ti(SimpleNamespace(state="queued"))) is False


def test_ingest_sql_is_read_from_files_and_rendered() -> None:
    """Test that the ingest SQL files load, render every placeholder and split into the expected statements."""
    m = load("fleet_lakehouse_ingest")
    run_id = "scheduled__2026-03-01T00:05:00+00:00"
    assert m.stage_table_name(run_id) == m.stage_table_name(run_id) and m.stage_table_name(run_id).isidentifier()
    assert m.recent_dt_glob(datetime(2026, 3, 1, tzinfo=UTC)) == "{2026-02-28,2026-03-01}"
    values = m.ingest_placeholders(run_id)
    stage = m.read_sql("fleet_ingester/01_stage.sql", **values)
    load_ = m.read_sql("fleet_ingester/02_load.sql", **values)
    assert [s.split()[0] for s in stage] == ["DROP", "CREATE", "INSERT", "INSERT"]
    assert [s.split()[0] for s in load_] == ["DROP", "CREATE", "INSERT", "INSERT", "INSERT"]
    assert f"{values['STAGE_TABLE']}_events" in load_[1] and "LIMIT 1 BY event_id" in load_[1]
    assert "NOT IN" in load_[2] and "(operator_id, transport_mode, vehicle_id, event_ts, event_id)" in load_[2]
    rendered = "\n".join(stage + load_)
    assert "{{" not in rendered and values["STAGE_TABLE"] in rendered
    assert len(m.read_sql("run_log/create.sql")) == 1
    inserts = m.read_sql("run_log/insert.sql")
    db = os.environ["CLICKHOUSE_DATABASE"]
    assert len(inserts) == 1 and f"{db}.dag_run_log" in inserts[0]


@pytest.mark.parametrize("dag_id", sorted(EXPECTED))
def test_every_dag_keeps_start_and_end_operators(dagbag: DagBag, dag_id: str) -> None:
    """Test that every DAG keeps its ``start`` and ``end`` empty operators.

    Args:
        dagbag: Parsed DAGs.
        dag_id: DAG under test.
    """
    dag = dagbag.get_dag(dag_id)
    for task_id in ("start", "end"):
        assert dag.get_task(task_id).task_type == "EmptyOperator"


@pytest.mark.parametrize(("params", "new_files", "expected"), [
    ({"force": True}, None, True),
    ({"force": False}, 3, True),
    ({"force": False}, 0, False),
])
def test_check_for_new_data(
    monkeypatch: pytest.MonkeyPatch, params: dict[str, bool], new_files: int | None, expected: bool
) -> None:
    """Test that the transform runs when forced or when new files were loaded, and skips otherwise.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        params: DAG run params.
        new_files: Count the watermark query returns; ``None`` when ClickHouse must not be queried.
        expected: Whether the short-circuit lets the run continue.
    """
    module = load("fleet_dbt_transform")
    commands: list[str] = []

    class FakeClient:
        """Stand-in ClickHouse client returning ``new_files`` for the watermark query."""

        def __enter__(self) -> FakeClient:
            """Return the fake client.

            Returns:
                This client.
            """
            return self

        def __exit__(self, *exc: object) -> None:
            """Do nothing on exit.

            Args:
                *exc: Exception details, ignored.
            """

        def command(self, statement: str) -> int:
            """Record a statement and return the configured file count.

            Args:
                statement: SQL statement.

            Returns:
                ``new_files`` (or 0).
            """
            commands.append(statement)
            return new_files or 0

    monkeypatch.setattr(module, "get_clickhouse_client", FakeClient)
    assert module.check_for_new_data.function(params=params) is expected
    assert (commands == []) is (new_files is None)
    if commands:
        assert "dag_run_log" in commands[0] and "lakehouse_ingest_log" in commands[-1]
