"""Unit and integration tests for Bronze -> Silver curation, Quarantine, and LocalEndToEndSink."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import duckdb

from fleet_telemetry.bridge.sources import stream_fixture_file, stream_simulated_helsinki_fleet
from fleet_telemetry.lakehouse.local_pipeline import LocalEndToEndSink
from fleet_telemetry.lakehouse.silver_curation import (
    curate_bronze_directory,
    curate_events_to_parquet,
    write_bronze_batch_local,
)

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "hsl_sample_events.jsonl"


def test_bronze_to_silver_dedup_quarantine_and_reconciliation(tmp_path: Path) -> None:
    events = list(stream_fixture_file(FIXTURE_PATH))
    # Duplicate first event to verify exact deduplication
    with_dupe = [events[0], *events]

    written = write_bronze_batch_local(with_dupe, tmp_path, batch_id="test01")
    assert len(written) == 1

    ref = datetime(2026, 6, 6, 12, 0, 0, tzinfo=UTC)
    report = curate_events_to_parquet(with_dupe, tmp_path, batch_id="test01", reference_now=ref)

    assert report.bronze_total == 6
    assert report.duplicates_removed == 1
    assert report.silver_valid == 4
    assert report.quarantined == 1
    assert report.reconciled is True

    # Query written Parquet via DuckDB to confirm lakehouse readability
    con = duckdb.connect()
    silver_count = con.execute(
        f"SELECT count(*) FROM read_parquet('{tmp_path}/silver/telemetry/**/*.parquet')"
    ).fetchone()
    assert silver_count is not None and silver_count[0] == 4

    quarantine_row = con.execute(
        f"SELECT vehicle_id, quarantine_reasons FROM read_parquet('{tmp_path}/quarantine/telemetry/**/*.parquet')"
    ).fetchone()
    assert quarantine_row is not None
    assert quarantine_row[0] == "18:904"
    assert "MISSING_COORDINATES" in quarantine_row[1]


def test_local_end_to_end_sink_and_bronze_rescan(tmp_path: Path) -> None:
    events = list(stream_simulated_helsinki_fleet(num_vehicles=8, total_events=60, seed=99))
    sink = LocalEndToEndSink(lakehouse_dir=tmp_path)
    res = sink.send_batch(events)
    assert res["accepted"] == 60
    assert (tmp_path / "device_twins.json").exists()

    # Full Bronze rescan produces identical reconciled counts
    rescan = curate_bronze_directory(tmp_path)
    assert rescan.bronze_total == 60
    assert rescan.reconciled is True
    assert rescan.silver_valid > 0
