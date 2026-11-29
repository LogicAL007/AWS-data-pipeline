"""Versioned Pydantic v2 event contracts for Helsinki HSL HFP fleet telemetry."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator


class TransportMode(StrEnum):
    """Normalized HSL public fleet vehicle modes."""

    BUS = "bus"
    TRAM = "tram"
    TRAIN = "train"
    METRO = "metro"
    FERRY = "ferry"
    UBUS = "ubus"
    ROBOT = "robot"
    UNKNOWN = "unknown"


class AnomalyAlert(BaseModel):
    """Derived real-time operational safety or SLA alert."""

    alert_code: str
    severity: Literal["INFO", "WARNING", "CRITICAL"]
    message: str


def compute_event_id(
    operator_id: str,
    vehicle_id: str,
    event_type: str,
    event_ts: datetime,
    odometer_m: int | None = None,
) -> str:
    """Compute a deterministic idempotency key for at-least-once stream processing."""
    normalized_ts = event_ts.astimezone(UTC).isoformat(timespec="milliseconds")
    raw = f"{operator_id}|{vehicle_id}|{event_type}|{normalized_ts}|{odometer_m if odometer_m is not None else ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class TelemetryEventV1(BaseModel):
    """Canonical schema v1.0 for live HSL High-Frequency Positioning (HFP) events.

    Note on HSL delay semantics (`delay_sec`):
      HSL reports `dl` in seconds where negative values mean LATE (behind schedule)
      and positive values mean EARLY (ahead of schedule).
    """

    schema_version: Literal["1.0"] = "1.0"
    event_id: str = Field(..., min_length=12, max_length=64)
    event_type: str = Field(default="VP", min_length=2, max_length=16)
    transport_mode: TransportMode = Field(default=TransportMode.UNKNOWN)

    operator_id: str = Field(..., min_length=1, max_length=32)
    vehicle_id: str = Field(..., min_length=1, max_length=64)
    route_id: str | None = Field(default=None, max_length=64)
    route_short_name: str | None = Field(default=None, max_length=32)
    direction_id: str | None = Field(default=None, max_length=8)
    headsign: str | None = Field(default=None, max_length=128)

    event_ts: datetime
    ingested_ts: datetime = Field(default_factory=lambda: datetime.now(UTC))

    latitude: float | None = Field(default=None)
    longitude: float | None = Field(default=None)
    speed_mps: float | None = Field(default=None)
    acceleration_mps2: float | None = Field(default=None)
    heading_deg: int | None = Field(default=None)
    odometer_m: int | None = Field(default=None)
    delay_sec: int | None = Field(default=None)
    door_open: bool | None = Field(default=None)
    location_source: str | None = Field(default=None, max_length=16)
    occupancy_level: int | None = Field(default=None)
    is_offline_replay: bool = Field(default=False)

    @field_validator("event_ts", "ingested_ts", mode="after")
    @classmethod
    def ensure_utc(cls, value: datetime) -> datetime:
        """Normalize naive or offset timestamps to UTC."""
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def speed_kph(self) -> float | None:
        """Vehicle speed converted from m/s to km/h."""
        if self.speed_mps is None:
            return None
        return round(self.speed_mps * 3.6, 2)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def event_lag_sec(self) -> float:
        """Difference between ingestion time and vehicle event timestamp in seconds."""
        return round((self.ingested_ts - self.event_ts).total_seconds(), 3)

    def detect_anomalies(self) -> list[AnomalyAlert]:
        """Derive real-time safety, sensor, and SLA anomaly alerts from telemetry."""
        alerts: list[AnomalyAlert] = []

        if self.acceleration_mps2 is not None:
            if self.acceleration_mps2 <= -3.5:
                alerts.append(
                    AnomalyAlert(
                        alert_code="HARSH_BRAKING",
                        severity="CRITICAL",
                        message=f"Harsh deceleration detected ({self.acceleration_mps2:.2f} m/s^2)",
                    )
                )
            elif self.acceleration_mps2 >= 3.0:
                alerts.append(
                    AnomalyAlert(
                        alert_code="HARSH_ACCELERATION",
                        severity="WARNING",
                        message=f"Harsh acceleration detected ({self.acceleration_mps2:.2f} m/s^2)",
                    )
                )

        if self.door_open is True and self.speed_mps is not None and self.speed_mps > 2.0:
            alerts.append(
                AnomalyAlert(
                    alert_code="DOOR_OPEN_MOVING",
                    severity="CRITICAL",
                    message=f"Doors open while moving at {self.speed_mps * 3.6:.1f} km/h",
                )
            )

        if self.delay_sec is not None and self.delay_sec <= -600:
            alerts.append(
                AnomalyAlert(
                    alert_code="SEVERE_DELAY",
                    severity="WARNING",
                    message=f"Vehicle behind schedule by {abs(self.delay_sec) // 60} min",
                )
            )

        if (
            self.latitude is None
            or self.longitude is None
            or (self.location_source and self.location_source.upper() in {"N/A", "MAN"})
        ):
            alerts.append(
                AnomalyAlert(
                    alert_code="GPS_DEGRADED",
                    severity="INFO",
                    message=f"Degraded location fix (source={self.location_source})",
                )
            )

        return alerts

    def to_kinesis_payload(self) -> str:
        """Serialize canonical event to compact UTF-8 JSON for Kinesis."""
        return self.model_dump_json()


class BatchTelemetryRequest(BaseModel):
    """Batch ingestion payload accepted by POST /v1/telemetry/batch."""

    events: list[TelemetryEventV1] = Field(..., min_length=1, max_length=500)
