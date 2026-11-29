"""Physical and geospatial data-quality validation for the Silver lakehouse layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from fleet_telemetry.contracts.events import TelemetryEventV1

# Helsinki Metropolitan / Uusimaa generous operational bounding box
HELSINKI_LAT_MIN = 59.5
HELSINKI_LAT_MAX = 61.2
HELSINKI_LON_MIN = 23.0
HELSINKI_LON_MAX = 26.5

MAX_SPEED_MPS = 65.0  # ~234 km/h (accommodates commuter rail)
MIN_ACCEL_MPS2 = -15.0
MAX_ACCEL_MPS2 = 15.0
MAX_FUTURE_SKEW_SEC = 300


@dataclass(frozen=True)
class QualityResult:
    """Outcome of Silver data-quality contract validation."""

    is_valid: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)


def validate_silver_quality(
    event: TelemetryEventV1,
    reference_now: datetime | None = None,
) -> QualityResult:
    """Validate physical sensor and geographic bounds for Bronze -> Silver promotion.

    Invalid records are NEVER dropped; they are routed to S3 Silver Quarantine with
    structured `reasons` for root-cause inspection and replay.
    """
    reasons: list[str] = []
    now = reference_now.astimezone(UTC) if reference_now else datetime.now(UTC)

    if event.latitude is None or event.longitude is None:
        reasons.append("MISSING_COORDINATES")
    else:
        if not (HELSINKI_LAT_MIN <= event.latitude <= HELSINKI_LAT_MAX):
            reasons.append("LATITUDE_OUT_OF_BOUNDS")
        if not (HELSINKI_LON_MIN <= event.longitude <= HELSINKI_LON_MAX):
            reasons.append("LONGITUDE_OUT_OF_BOUNDS")

    if event.speed_mps is not None and not (0.0 <= event.speed_mps <= MAX_SPEED_MPS):
        reasons.append("SPEED_OUT_OF_BOUNDS")

    if event.acceleration_mps2 is not None and not (
        MIN_ACCEL_MPS2 <= event.acceleration_mps2 <= MAX_ACCEL_MPS2
    ):
        reasons.append("ACCELERATION_OUT_OF_BOUNDS")

    if event.heading_deg is not None and not (0 <= event.heading_deg <= 360):
        reasons.append("HEADING_OUT_OF_BOUNDS")

    if event.odometer_m is not None and event.odometer_m < 0:
        reasons.append("NEGATIVE_ODOMETER")

    if event.event_ts > now + timedelta(seconds=MAX_FUTURE_SKEW_SEC):
        reasons.append("EVENT_TIMESTAMP_IN_FUTURE")

    return QualityResult(is_valid=len(reasons) == 0, reasons=tuple(reasons))
