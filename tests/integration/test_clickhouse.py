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
    """Connect to ClickHouse and apply the schema, skipping when it is unreachable.

    Yields:
        A ClickHouse client.
    """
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
    """Empty the tables the ClickHouse tests write to.

    Args:
        ch: ClickHouse client.
        db: Database name.
    """
    for table in [
        "raw_telemetry_events", "quarantined_telemetry_events", "agg_fleet_1m",
        "agg_vehicle_health_hourly", "lakehouse_ingest_log", "pipeline_run_log",
    ]:
        ch.command(f"TRUNCATE TABLE IF EXISTS {db}.{table}")


def test_push_loader_populates_tables_and_materialized_views(ch: Any) -> None:
    """Test that the push loader fills the raw, quarantine and rollup tables, and dedupes a reload on write."""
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

    assert loader.insert_events(events) == 0
    assert ch.command(f"SELECT count() FROM {db}.raw_telemetry_events") == 4
    assert ch.command(f"SELECT countMerge(event_count) FROM {db}.agg_fleet_1m") == 4
