from __future__ import annotations

from datetime import UTC, datetime

from run_log import build_run_row

DAG_RUN = {"dag_id": "dag", "dag_run_id": "run", "run_type": "scheduled",
           "start_date": "2026-11-29T03:36:00Z", "end_date": None}
NOW = datetime(2026, 11, 29, 3, 36, 30, tzinfo=UTC)


def test_successful_run_row() -> None:
    """Test the run-log row for a run whose tasks all succeeded or were skipped."""
    tasks = [{"task_id": "start", "state": "success"}, {"task_id": "load", "state": "skipped"},
             {"task_id": "log_run", "state": "running"}, {"task_id": "end", "state": None}]
    row = build_run_row(DAG_RUN, tasks, exclude={"log_run", "end"}, now=NOW)
    assert row == {
        "dag_id": "dag", "run_id": "run", "run_type": "scheduled", "state": "success",
        "start_date": "2026-11-29 03:36:00.000000", "end_date": "2026-11-29 03:36:30.000000",
        "duration_sec": 30.0, "failed_tasks": [],
    }


def test_failed_tasks_mark_the_run_failed() -> None:
    """Test that failed and upstream-failed tasks mark the run failed and are listed in sorted order."""
    tasks = [{"task_id": "b", "state": "upstream_failed"}, {"task_id": "a", "state": "failed"},
             {"task_id": "end", "state": "failed"}]
    row = build_run_row(DAG_RUN, tasks, exclude={"end"}, now=NOW)
    assert row["state"] == "failed" and row["failed_tasks"] == ["a", "b"]
