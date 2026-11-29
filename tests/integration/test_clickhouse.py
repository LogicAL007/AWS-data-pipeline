"""ClickHouse integration: DDL, push loader and materialized views.

S3 pull ingestion is DAG code (airflow/dags/fleet_lakehouse_ingest.py); its tests run in the
Airflow image (airflow/tests) and end to end in `make e2e`.

Runs against a real ClickHouse (Docker Compose / CI service). Skipped when none answers unless
REQUIRE_CLICKHOUSE=1. The S3 pull test also needs LocalStack S3 reachable from both the test
runner (LOCALSTACK_URL, default http://localhost:4566) and the ClickHouse server
(CLICKHOUSE_S3_ENDPOINT, e.g. http://localstack:4566).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from fleet_telemetry.bridge.sources import stream_fixture_file
from fleet_telemetry.config import Settings
from fleet_telemetry.lakehouse.clickhouse_schema import apply_schema_dir, get_clickhouse_client
from fleet_telemetry.lakehouse.local_pipeline import ClickHouseAnalyticalLoader
from tests.conftest import clickhouse_required
from tests.integration.test_aws_lakehouse_path import FIXTURE_PATH

pytestmark = pytest.mark.clickhouse


@pytest.fixture(scope="module")
def ch() -> Iterator[Any]:
    settings = Settings()
    try:
        client = get_clickhouse_client(settings, connect_timeout=2.0)
        client.command("SELECT 1")
    except Exception as exc:
        if clickhouse_required():
            raise
        pytest.skip(f"ClickHouse not reachable: {exc}")
    apply_schema_dir(client, database=settings.clickhouse_database)
    yield client


def _truncate(ch: Any, db: str) -> None:
    for table in [
        "raw_telemetry_events", "quarantined_telemetry_events", "agg_fleet_1m",
        "agg_vehicle_health_hourly", "lakehouse_ingest_log", "pipeline_run_log",
    ]:
        ch.command(f"TRUNCATE TABLE IF EXISTS {db}.{table}")


def test_push_loader_populates_tables_and_materialized_views(ch: Any) -> None:
    settings = Settings()
    db = settings.clickhouse_database
    _truncate(ch, db)
    events = list(stream_fixture_file(FIXTURE_PATH, refresh_timestamps=True))
    loader = ClickHouseAnalyticalLoader.from_settings(settings)
    assert loader.insert_events(events) == 4

    assert ch.command(f"SELECT count() FROM {db}.raw_telemetry_events FINAL") == 4
    assert ch.command(f"SELECT count() FROM {db}.quarantined_telemetry_events") == 1
    assert ch.command(f"SELECT countMerge(event_count) FROM {db}.agg_fleet_1m") == 4
    assert ch.command(f"SELECT sum(total_events) FROM {db}.agg_vehicle_health_hourly") == 4

    # Re-loading the same events is collapsed by ReplacingMergeTree
    loader.insert_events(events)
    assert ch.command(f"SELECT count() FROM {db}.raw_telemetry_events FINAL") == 4

