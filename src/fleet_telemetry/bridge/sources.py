from __future__ import annotations

import contextlib
import json
import logging
import math
import queue
import random
import ssl
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fleet_telemetry.bridge.hsl_parser import parse_hsl_message
from fleet_telemetry.contracts.events import (
    TelemetryEventV1,
    TransportMode,
    compute_event_id,
)

logger = logging.getLogger(__name__)


def stream_hsl_mqtt(
    host: str = "mqtt.hsl.fi",
    port: int = 8883,
    topic: str = "/hfp/v2/journey/ongoing/vp/#",
    max_events: int | None = None,
    duration_sec: float | None = None,
) -> Iterator[TelemetryEventV1]:
    """Stream live 1 Hz vehicle telemetry from Helsinki HSL public MQTT TLS broker."""
    import paho.mqtt.client as mqtt
    from paho.mqtt.enums import CallbackAPIVersion

    msg_queue: queue.Queue[tuple[str, bytes]] = queue.Queue(maxsize=5000)

    def on_connect(
        client: Any,
        _userdata: Any,
        _flags: Any,
        reason_code: Any,
        _properties: Any = None,
    ) -> None:
        """Subscribe to the HFP topic once the MQTT connection is established.

        Args:
            client: Connected paho MQTT client.
            _userdata: Unused user data.
            _flags: Unused connection flags.
            reason_code: Broker connection result, logged.
            _properties: Unused MQTT v5 properties.
        """
        logger.info("Connected to HSL MQTT broker %s:%s (rc=%s)", host, port, reason_code)
        client.subscribe(topic, qos=0)

    def on_message(_client: Any, _userdata: Any, msg: Any) -> None:
        """Buffer an incoming MQTT frame, evicting the oldest one when the buffer is full.

        Keeping the freshest telemetry matters more than keeping every frame.

        Args:
            _client: Unused MQTT client.
            _userdata: Unused user data.
            msg: Received message with ``topic`` and ``payload``.
        """
        frame = (msg.topic, bytes(msg.payload))
        try:
            msg_queue.put_nowait(frame)
        except queue.Full:
            with contextlib.suppress(queue.Empty):
                msg_queue.get_nowait()
            with contextlib.suppress(queue.Full):
                msg_queue.put_nowait(frame)
            logger.warning("MQTT local buffer full; dropped oldest telemetry frame")

    client = mqtt.Client(callback_api_version=CallbackAPIVersion.VERSION2)
    client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(host, port, keepalive=60)
    client.loop_start()

    emitted = 0
    deadline = (time.monotonic() + duration_sec) if duration_sec else None

    try:
        while True:
            if max_events is not None and emitted >= max_events:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break

            try:
                msg_topic, payload = msg_queue.get(timeout=0.5)
            except queue.Empty:
                continue

            try:
                event = parse_hsl_message(msg_topic, payload)
                emitted += 1
                yield event
            except Exception as exc:
                logger.warning("Skipping unparseable HSL MQTT frame: %s", exc)
    finally:
        client.loop_stop()
        client.disconnect()


def stream_fixture_file(
    fixture_path: Path,
    refresh_timestamps: bool = False,
) -> Iterator[TelemetryEventV1]:
    """Yield recorded HSL HFP events from a JSONL fixture (`{"topic": ..., "payload": ...}`)."""
    now = datetime.now(UTC)
    with fixture_path.open("r", encoding="utf-8") as fh:
        for line_num, raw_line in enumerate(fh, start=1):
            line = raw_line.strip()
            if not line:
                continue
            record = json.loads(line)
            if "topic" in record and "payload" in record:
                event = parse_hsl_message(
                    topic=record["topic"],
                    payload_bytes=json.dumps(record["payload"]),
                    ingested_ts=now if refresh_timestamps else None,
                )
            else:
                event = TelemetryEventV1.model_validate(record)

            if refresh_timestamps:
                new_ts = now - timedelta(seconds=max(0, 20 - line_num))
                event = event.model_copy(
                    update={
                        "event_ts": new_ts,
                        "ingested_ts": now,
                        "event_id": compute_event_id(
                            event.operator_id,
                            event.vehicle_id,
                            event.event_type,
                            new_ts,
                            event.odometer_m,
                        ),
                    }
                )
            yield event


def stream_simulated_helsinki_fleet(
    num_vehicles: int = 25,
    total_events: int = 250,
    duplicate_rate: float = 0.05,
    offline_replay_rate: float = 0.08,
    corrupt_rate: float = 0.04,
    seed: int = 42,
) -> Iterator[TelemetryEventV1]:
    """Generate realistic Helsinki fleet telemetry with configurable chaos injection.

    Produces moving vehicles along Helsinki corridors plus realistic anomalies:
      - Duplicate deliveries (tests idempotency)
      - Out-of-order offline tunnel replays (tests DynamoDB monotonic timestamp guard)
      - Out-of-bounds / null GPS poison pills (tests Silver Quarantine)
      - Harsh braking & severe delay alerts (tests real-time anomaly detection)
    """
    rng = random.Random(seed)
    modes = [
        TransportMode.BUS,
        TransportMode.BUS,
        TransportMode.TRAM,
        TransportMode.TRAIN,
        TransportMode.METRO,
        TransportMode.FERRY,
    ]
    routes = [
        ("1040", "40", "Elielinaukio"),
        ("1055", "55", "Koskela"),
        ("1004", "4", "Katajanokka"),
        ("1009", "9", "Jätkäsaari"),
        ("3001I", "I", "Helsinki Airport"),
        ("1019", "19", "Suomenlinna"),
    ]

    vehicles: list[dict[str, Any]] = []
    for idx in range(num_vehicles):
        operator_id = rng.choice(["18", "22", "40", "50"])
        route_id, short_name, headsign = routes[idx % len(routes)]
        vehicles.append(
            {
                "operator_id": operator_id,
                "vehicle_id": f"{operator_id}:{1000 + idx}",
                "mode": modes[idx % len(modes)],
                "route_id": route_id,
                "short_name": short_name,
                "headsign": headsign,
                "lat": 60.1699 + rng.uniform(-0.04, 0.05),
                "lon": 24.9384 + rng.uniform(-0.08, 0.08),
                "heading": rng.randint(0, 359),
                "odometer_m": rng.randint(120_000, 950_000),
                "delay_sec": rng.randint(-420, 120),
            }
        )

    base_ts = datetime.now(UTC)
    recent_events: list[TelemetryEventV1] = []

    for step in range(total_events):
        if recent_events and rng.random() < duplicate_rate:
            yield rng.choice(recent_events)
            continue

        veh = vehicles[step % num_vehicles]
        speed_mps = round(rng.uniform(0.0, 22.0), 2)
        acc = round(rng.gauss(0.0, 0.9), 2)
        if rng.random() < 0.04:
            acc = round(rng.uniform(-5.5, -3.6), 2)

        heading_rad = math.radians(veh["heading"])
        veh["lat"] += math.cos(heading_rad) * speed_mps * 0.00001
        veh["lon"] += math.sin(heading_rad) * speed_mps * 0.00002
        veh["heading"] = (veh["heading"] + rng.randint(-15, 15)) % 360
        veh["odometer_m"] += int(speed_mps * 2)
        veh["delay_sec"] = max(-1200, min(300, veh["delay_sec"] + rng.randint(-25, 20)))

        ingested_ts = base_ts + timedelta(milliseconds=step * 250)
        is_offline = rng.random() < offline_replay_rate
        event_ts = (
            ingested_ts - timedelta(minutes=rng.randint(3, 18))
            if is_offline
            else ingested_ts - timedelta(milliseconds=rng.randint(50, 900))
        )

        lat: float | None = round(veh["lat"], 6)
        lon: float | None = round(veh["lon"], 6)
        loc_source = "GPS"

        if rng.random() < corrupt_rate:
            chaos_kind = rng.choice(["null_gps", "bad_lat", "bad_speed"])
            if chaos_kind == "null_gps":
                lat, lon, loc_source = None, None, "N/A"
            elif chaos_kind == "bad_lat":
                lat = 0.0
            elif chaos_kind == "bad_speed":
                speed_mps = 140.0

        event = TelemetryEventV1(
            event_id=compute_event_id(
                veh["operator_id"],
                veh["vehicle_id"],
                "VP",
                event_ts,
                veh["odometer_m"],
            ),
            event_type="VP",
            transport_mode=veh["mode"],
            operator_id=veh["operator_id"],
            vehicle_id=veh["vehicle_id"],
            route_id=veh["route_id"],
            route_short_name=veh["short_name"],
            direction_id=str(rng.choice([1, 2])),
            headsign=veh["headsign"],
            event_ts=event_ts,
            ingested_ts=ingested_ts,
            latitude=lat,
            longitude=lon,
            speed_mps=speed_mps,
            acceleration_mps2=acc,
            heading_deg=veh["heading"],
            odometer_m=veh["odometer_m"],
            delay_sec=veh["delay_sec"],
            door_open=(speed_mps < 0.5 and rng.random() < 0.4),
            location_source=loc_source,
            occupancy_level=rng.randint(0, 100),
            is_offline_replay=is_offline,
        )
        recent_events.append(event)
        if len(recent_events) > 50:
            recent_events.pop(0)
        yield event
