"""One row per DAG run for `fleet_analytics.dag_run_log`, written by each DAG's `log_run` task.

    row = build_run_row(dag_run, task_instances, exclude={"log_run", "end"})
    client.command(read_sql("run_log/insert.sql")[0], parameters=row)

`log_run` runs inside the run it records, so the run has no end date yet: the end is "now".
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

FAILED_STATES = {"failed", "upstream_failed"}


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(UTC) if value else None


def _literal(value: datetime | None) -> str | None:
    """ClickHouse DateTime64 literal (UTC); None stays NULL."""
    return value.strftime("%Y-%m-%d %H:%M:%S.%f") if value else None


def build_run_row(
    dag_run: dict[str, Any],
    task_instances: Iterable[dict[str, Any]],
    exclude: Iterable[str] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """The run's row: success unless a task (other than `exclude`) failed."""
    skip = set(exclude)
    failed = sorted(
        t["task_id"] for t in task_instances if t["task_id"] not in skip and t.get("state") in FAILED_STATES
    )
    start = _parse(dag_run.get("start_date"))
    end = _parse(dag_run.get("end_date")) or (now or datetime.now(UTC))
    return {
        "dag_id": dag_run["dag_id"],
        "run_id": dag_run["dag_run_id"],
        "run_type": str(dag_run.get("run_type") or ""),
        "state": "failed" if failed else "success",
        "start_date": _literal(start),
        "end_date": _literal(end),
        "duration_sec": round((end - start).total_seconds(), 3) if start else None,
        "failed_tasks": failed,
    }
