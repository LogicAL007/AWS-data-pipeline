"""Parser converting raw Helsinki HSL HFP v2 MQTT topic + JSON into canonical events."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fleet_telemetry.contracts.events import (
    TelemetryEventV1,
    TransportMode,
    compute_event_id,
)

# HSL HFP v2 topic structure:
# /hfp/v2/journey/ongoing/{event_type}/{transport_mode}/{operator_id}/{vehicle_number}/
# {route_id}/{direction_id}/{headsign}/{start_time}/{next_stop}/{geohash_level}/{geohash}/...
_MODE_MAP: dict[str, TransportMode] = {
    "bus": TransportMode.BUS,
    "tram": TransportMode.TRAM,
    "train": TransportMode.TRAIN,
    "metro": TransportMode.METRO,
    "ferry": TransportMode.FERRY,
    "ubus": TransportMode.UBUS,
    "robot": TransportMode.ROBOT,
}


def parse_hsl_topic(topic: str) -> dict[str, str | None]:
    """Extract structured metadata fields from an HSL HFP v2 MQTT topic path."""
    parts = [segment for segment in topic.strip().split("/") if segment]
    # Expected prefix: ["hfp", "v2", "journey", "ongoing", event_type, mode, oper, veh, route, dir, headsign, ...]
    if len(parts) < 8 or parts[0] != "hfp":
        return {}

    def _get(idx: int) -> str | None:
        if idx >= len(parts):
            return None
        val = parts[idx]
        return None if val in {"", "+", "#"} else val

    return {
        "event_type": (_get(4) or "vp").upper(),
        "transport_mode": (_get(5) or "unknown").lower(),
        "operator_id": _get(6),
        "vehicle_num": _get(7),
        "route_id": _get(8),
        "direction_id": _get(9),
        "headsign": _get(10),
    }


def parse_hsl_message(
    topic: str,
    payload_bytes: bytes | str,
    ingested_ts: datetime | None = None,
    offline_lag_threshold_sec: float = 30.0,
) -> TelemetryEventV1:
    """Parse an HSL HFP MQTT message into a canonical `TelemetryEventV1`."""
    now = ingested_ts.astimezone(UTC) if ingested_ts else datetime.now(UTC)
    raw_obj: dict[str, Any] = (
        json.loads(payload_bytes.decode("utf-8"))
        if isinstance(payload_bytes, (bytes, bytearray))
        else json.loads(payload_bytes)
    )

    topic_meta = parse_hsl_topic(topic)
    # HSL wraps payload inside a single top-level key like {"VP": {...}} or {"DOO": {...}}
    if len(raw_obj) == 1:
        top_key, body = next(iter(raw_obj.items()))
        if isinstance(body, dict):
            event_type = top_key.upper()
            payload = body
        else:
            event_type = (topic_meta.get("event_type") or "VP").upper()
            payload = raw_obj
    else:
        event_type = (topic_meta.get("event_type") or "VP").upper()
        payload = raw_obj

    operator_raw = payload.get("oper")
    operator_id = str(operator_raw) if operator_raw is not None else (topic_meta.get("operator_id") or "0")

    veh_raw = payload.get("veh")
    veh_num = str(veh_raw) if veh_raw is not None else (topic_meta.get("vehicle_num") or "unknown")
    vehicle_id = f"{operator_id}:{veh_num}"

    tst_raw = payload.get("tst")
    tsi_raw = payload.get("tsi")
    if isinstance(tst_raw, str):
        event_ts = datetime.fromisoformat(tst_raw.replace("Z", "+00:00")).astimezone(UTC)
    elif isinstance(tsi_raw, (int, float)):
        event_ts = datetime.fromtimestamp(float(tsi_raw), tz=UTC)
    else:
        event_ts = now

    odometer_raw = payload.get("odo")
    odometer_m = int(odometer_raw) if odometer_raw is not None else None

    drst_raw = payload.get("drst")
    door_open = bool(int(drst_raw)) if drst_raw is not None else None

    mode_key = (topic_meta.get("transport_mode") or "unknown").lower()
    transport_mode = _MODE_MAP.get(mode_key, TransportMode.UNKNOWN)

    route_id = str(payload["route"]) if payload.get("route") is not None else topic_meta.get("route_id")
    direction_id = str(payload["dir"]) if payload.get("dir") is not None else topic_meta.get("direction_id")
    route_short_name = str(payload["desi"]) if payload.get("desi") is not None else None

    event_id = compute_event_id(
        operator_id=operator_id,
        vehicle_id=vehicle_id,
        event_type=event_type,
        event_ts=event_ts,
        odometer_m=odometer_m,
    )

    lag_sec = (now - event_ts).total_seconds()

    return TelemetryEventV1(
        event_id=event_id,
        event_type=event_type,
        transport_mode=transport_mode,
        operator_id=operator_id,
        vehicle_id=vehicle_id,
        route_id=route_id,
        route_short_name=route_short_name,
        direction_id=direction_id,
        headsign=topic_meta.get("headsign"),
        event_ts=event_ts,
        ingested_ts=now,
        latitude=float(payload["lat"]) if payload.get("lat") is not None else None,
        longitude=float(payload["long"]) if payload.get("long") is not None else None,
        speed_mps=float(payload["spd"]) if payload.get("spd") is not None else None,
        acceleration_mps2=float(payload["acc"]) if payload.get("acc") is not None else None,
        heading_deg=int(payload["hdg"]) if payload.get("hdg") is not None else None,
        odometer_m=odometer_m,
        delay_sec=int(payload["dl"]) if payload.get("dl") is not None else None,
        door_open=door_open,
        location_source=str(payload["loc"]) if payload.get("loc") is not None else None,
        occupancy_level=int(payload["occu"]) if payload.get("occu") is not None else None,
        is_offline_replay=lag_sec > offline_lag_threshold_sec,
    )
