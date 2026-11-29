from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC
from pathlib import Path
from typing import Any, ClassVar

from fleet_telemetry.bridge.sinks import TelemetrySink
from fleet_telemetry.config import Settings
from fleet_telemetry.contracts.events import TelemetryEventV1
from fleet_telemetry.contracts.validator import validate_silver_quality
from fleet_telemetry.lakehouse.silver_curation import (
    curate_events_to_parquet,
    write_bronze_batch_local,
)

logger = logging.getLogger(__name__)


class ClickHouseAnalyticalLoader:
    """Pushes curated events straight into ClickHouse (`ReplacingMergeTree`).

    Used by the zero-Docker local pipeline (`make live-burst` / `sim-burst`). In AWS (and the
    Docker Compose stack) ClickHouse instead *pulls* Silver Parquet from S3 — see
    the Airflow `fleet_lakehouse_ingest` DAG. Both paths write identical rows.
    """

    COLUMNS: ClassVar[list[str]] = [
        "event_id",
        "schema_version",
        "event_type",
        "transport_mode",
        "operator_id",
        "vehicle_id",
        "route_id",
        "route_short_name",
        "direction_id",
        "headsign",
        "event_ts",
        "ingested_ts",
        "latitude",
        "longitude",
        "speed_mps",
        "speed_kph",
        "acceleration_mps2",
        "heading_deg",
        "odometer_m",
        "delay_sec",
        "door_open",
        "location_source",
        "occupancy_level",
        "is_offline_replay",
        "anomaly_codes",
        "has_critical_anomaly",
    ]
    QUARANTINE_COLUMNS: ClassVar[list[str]] = [
        "event_id",
        "vehicle_id",
        "operator_id",
        "event_ts",
        "ingested_ts",
        "quarantine_reasons",
        "raw_payload",
    ]

    def __init__(
        self,
        host: str = "localhost",
        port: int = 8123,
        username: str = "fleet_admin",
        password: str = "fleet_local_dev",
        database: str = "fleet_analytics_dev",
        connect_timeout: float = 2.0,
    ) -> None:
        """Connect to ClickHouse for direct (push) loading of curated events.

        Args:
            host: ClickHouse host.
            port: ClickHouse HTTP port.
            username: ClickHouse user.
            password: Password for that user.
            database: Target database.
            connect_timeout: Connection timeout in seconds.
        """
        import clickhouse_connect

        self._client = clickhouse_connect.get_client(
            host=host,
            port=port,
            username=username,
            password=password,
            database=database,
            connect_timeout=connect_timeout,
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> ClickHouseAnalyticalLoader:
        """Create a loader from the application settings.

        Args:
            settings: Settings holding the ClickHouse connection values.

        Returns:
            A connected loader.
        """
        return cls(
            host=settings.clickhouse_host,
            port=settings.clickhouse_port,
            username=settings.clickhouse_user,
            password=settings.clickhouse_password.get_secret_value(),
            database=settings.clickhouse_database,
        )

    def _existing_event_ids(self, rows: list[list[Any]]) -> set[str]:
        """Return the event ids of ``rows`` that are already in ``raw_telemetry_events``.

        The lookup is bounded by the batch's ``event_ts`` range, so ClickHouse prunes it by
        partition and min/max index; its cost follows the batch, not the table.

        Args:
            rows: Raw rows in ``COLUMNS`` order.

        Returns:
            The event ids that must not be inserted again.
        """
        ts_index = self.COLUMNS.index("event_ts")
        timestamps = [row[ts_index] for row in rows]
        result = self._client.query(
            "SELECT event_id FROM raw_telemetry_events "
            "WHERE event_ts BETWEEN {lo:DateTime64(3, 'UTC')} AND {hi:DateTime64(3, 'UTC')} "
            "AND has({ids:Array(String)}, event_id)",
            parameters={"lo": min(timestamps), "hi": max(timestamps), "ids": [row[0] for row in rows]},
        )
        return {str(event_id) for (event_id,) in result.result_rows}

    def insert_events(self, events: Sequence[TelemetryEventV1]) -> int:
        """Validate, deduplicate on write and insert curated events.

        Deduplication matches the S3 pull load (``fleet_ingester/02_load.sql``): first within the
        batch, then against events already in ``raw_telemetry_events``, so the raw table and its
        materialized views count every event once and no query needs ``FINAL``.

        Args:
            events: Telemetry events to load.

        Returns:
            Number of new rows written to ``raw_telemetry_events``.
        """
        valid_rows: list[list[Any]] = []
        quarantine_rows: list[list[Any]] = []
        seen: set[str] = set()

        for ev in events:
            if ev.event_id in seen:
                continue
            seen.add(ev.event_id)
            qr = validate_silver_quality(ev)
            if qr.is_valid:
                anomalies = ev.detect_anomalies()
                valid_rows.append(
                    [
                        ev.event_id,
                        ev.schema_version,
                        ev.event_type,
                        ev.transport_mode.value,
                        ev.operator_id,
                        ev.vehicle_id,
                        ev.route_id or "",
                        ev.route_short_name or "",
                        ev.direction_id or "",
                        ev.headsign or "",
                        ev.event_ts.astimezone(UTC),
                        ev.ingested_ts.astimezone(UTC),
                        ev.latitude,
                        ev.longitude,
                        ev.speed_mps,
                        ev.speed_kph,
                        ev.acceleration_mps2,
                        ev.heading_deg,
                        ev.odometer_m,
                        ev.delay_sec,
                        None if ev.door_open is None else int(ev.door_open),
                        ev.location_source or "UNKNOWN",
                        ev.occupancy_level,
                        int(ev.is_offline_replay),
                        [a.alert_code for a in anomalies],
                        int(any(a.severity == "CRITICAL" for a in anomalies)),
                    ]
                )
            else:
                quarantine_rows.append(
                    [
                        ev.event_id,
                        ev.vehicle_id,
                        ev.operator_id,
                        ev.event_ts.astimezone(UTC),
                        ev.ingested_ts.astimezone(UTC),
                        list(qr.reasons),
                        ev.to_kinesis_payload(),
                    ]
                )

        if valid_rows:
            existing = self._existing_event_ids(valid_rows)
            valid_rows = [row for row in valid_rows if row[0] not in existing]
        if valid_rows:
            self._client.insert("raw_telemetry_events", valid_rows, column_names=self.COLUMNS)
        if quarantine_rows:
            self._client.insert(
                "quarantined_telemetry_events", quarantine_rows, column_names=self.QUARANTINE_COLUMNS
            )
        return len(valid_rows)


def try_build_clickhouse_loader(settings: Settings) -> ClickHouseAnalyticalLoader | None:
    """Return a loader if ClickHouse answers, else None (local pipeline still works without it)."""
    try:
        return ClickHouseAnalyticalLoader.from_settings(settings)
    except Exception as exc:
        logger.info("ClickHouse not reachable at %s:%s (%s); continuing without it",
                    settings.clickhouse_host, settings.clickhouse_port, exc)
        return None


class LocalEndToEndSink(TelemetrySink):
    """Zero-Docker local pipeline sink (no AWS, no Docker).

    For each incoming batch (from live HSL MQTT or simulator):
      1. Lands raw immutable GZIP NDJSON into local Bronze.
      2. Curates into Silver Parquet + Quarantine Parquet with reconciliation.
      3. Maintains monotonic Device Twin state in `twins.json` (same semantics as DynamoDB).
      4. Optionally forwards valid/quarantined rows to ClickHouse if running locally.
    """

    def __init__(
        self,
        lakehouse_dir: Path,
        clickhouse_loader: ClickHouseAnalyticalLoader | None = None,
    ) -> None:
        """Create a sink that runs the whole lakehouse pipeline on the local disk.

        Args:
            lakehouse_dir: Root folder for Bronze, Silver, Quarantine and the device twins file.
            clickhouse_loader: Optional loader; when given, curated events are also pushed to ClickHouse.
        """
        self._lakehouse_dir = lakehouse_dir
        self._lakehouse_dir.mkdir(parents=True, exist_ok=True)
        self._twins_path = self._lakehouse_dir / "device_twins.json"
        self._twins: dict[str, dict[str, Any]] = self._load_twins()
        self._ch_loader = clickhouse_loader

    def _load_twins(self) -> dict[str, dict[str, Any]]:
        """Load the local device twins file.

        Returns:
            Twins keyed by vehicle id; empty if the file is missing or corrupt.
        """
        if self._twins_path.exists():
            try:
                loaded = json.loads(self._twins_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except json.JSONDecodeError:
                logger.warning("Corrupt local twins cache; re-initializing")
        return {}

    def _update_monotonic_twins(self, events: Sequence[TelemetryEventV1]) -> None:
        """Update each vehicle's twin, ignoring events older than the twin's latest one.

        Late and offline replays therefore never overwrite newer state.

        Args:
            events: Telemetry events to apply.
        """
        for ev in events:
            ev_ts = ev.event_ts.astimezone(UTC).isoformat(timespec="milliseconds")
            existing = self._twins.get(ev.vehicle_id)
            if existing and existing.get("last_event_ts", "") >= ev_ts:
                continue

            anomalies = ev.detect_anomalies()
            severity_rank = {"CRITICAL": 3, "WARNING": 2, "INFO": 1}
            health = (
                max(anomalies, key=lambda a: severity_rank[a.severity]).severity
                if anomalies
                else "OK"
            )
            self._twins[ev.vehicle_id] = {
                "vehicle_id": ev.vehicle_id,
                "operator_id": ev.operator_id,
                "transport_mode": ev.transport_mode.value,
                "route_id": ev.route_id,
                "route_short_name": ev.route_short_name,
                "headsign": ev.headsign,
                "last_event_id": ev.event_id,
                "last_event_ts": ev_ts,
                "latitude": ev.latitude,
                "longitude": ev.longitude,
                "speed_mps": ev.speed_mps,
                "speed_kph": ev.speed_kph,
                "acceleration_mps2": ev.acceleration_mps2,
                "heading_deg": ev.heading_deg,
                "odometer_m": ev.odometer_m,
                "delay_sec": ev.delay_sec,
                "door_open": ev.door_open,
                "location_source": ev.location_source,
                "health_status": health,
                "active_alert_codes": [a.alert_code for a in anomalies],
                "alerts": [a.model_dump() for a in anomalies],
            }
        self._twins_path.write_text(json.dumps(self._twins, indent=2), encoding="utf-8")

    def send_batch(self, events: Sequence[TelemetryEventV1]) -> dict[str, int]:
        """Write Bronze, curate Silver and Quarantine, update twins and optionally load ClickHouse.

        A ClickHouse failure is logged and does not fail the batch: the Silver Parquet is already written.

        Args:
            events: Telemetry events to process.

        Returns:
            Counts of ``accepted`` and ``failed`` events.
        """
        if not events:
            return {"accepted": 0, "failed": 0}
        write_bronze_batch_local(events, self._lakehouse_dir)
        curate_events_to_parquet(events, self._lakehouse_dir)
        self._update_monotonic_twins(events)

        if self._ch_loader is not None:
            try:
                self._ch_loader.insert_events(events)
            except Exception as exc:
                logger.warning("ClickHouse insert failed; Silver Parquet still written: %s", exc)

        return {"accepted": len(events), "failed": 0}
