from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fleet_telemetry.bridge.hsl_parser import parse_hsl_message, parse_hsl_topic
from fleet_telemetry.bridge.sources import stream_fixture_file, stream_simulated_helsinki_fleet
from fleet_telemetry.contracts.events import TransportMode
from fleet_telemetry.contracts.validator import validate_silver_quality

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "hsl_sample_events.jsonl"


def test_parse_hsl_topic_extracts_metadata() -> None:
    """Test that an HFP topic is parsed into event type, mode, operator, vehicle, route and headsign."""
    topic = "/hfp/v2/journey/ongoing/vp/tram/0040/00422/1004/1/Katajanokka/14:30/1040402"
    meta = parse_hsl_topic(topic)
    assert meta["event_type"] == "VP"
    assert meta["transport_mode"] == "tram"
    assert meta["operator_id"] == "0040"
    assert meta["vehicle_num"] == "00422"
    assert meta["route_id"] == "1004"
    assert meta["headsign"] == "Katajanokka"


def test_parse_hsl_message_is_deterministic_and_detects_anomalies() -> None:
    """Test that parsing an HFP message gives a deterministic event id and flags its anomalies."""
    topic = "/hfp/v2/journey/ongoing/vp/tram/0040/00422/1004/1/Katajanokka/14:30"
    raw = json.dumps(
        {
            "VP": {
                "desi": "4",
                "dir": "1",
                "oper": 40,
                "veh": 422,
                "tst": "2026-06-06T11:56:54.102Z",
                "spd": 6.2,
                "hdg": 90,
                "lat": 60.1674,
                "long": 24.9522,
                "acc": -4.1,
                "dl": -640,
                "odo": 41200,
                "drst": 1,
                "loc": "GPS",
                "route": "1004",
            }
        }
    )
    now = datetime(2026, 6, 6, 11, 56, 55, tzinfo=UTC)
    ev1 = parse_hsl_message(topic, raw, ingested_ts=now)
    ev2 = parse_hsl_message(topic, raw, ingested_ts=now + timedelta(seconds=5))

    assert ev1.event_id == ev2.event_id
    assert ev1.transport_mode == TransportMode.TRAM
    assert ev1.vehicle_id == "40:422"
    assert ev1.speed_kph == 22.32
    assert ev1.is_offline_replay is False

    codes = {a.alert_code for a in ev1.detect_anomalies()}
    assert {"HARSH_BRAKING", "DOOR_OPEN_MOVING", "SEVERE_DELAY"}.issubset(codes)


def test_silver_quality_quarantines_missing_and_out_of_bounds_sensors() -> None:
    """Test that the Silver quality gate rejects missing coordinates and physically impossible sensor values."""
    events = list(stream_fixture_file(FIXTURE_PATH))
    assert len(events) == 5

    ref = datetime(2026, 6, 6, 12, 0, 0, tzinfo=UTC)
    valid_res = validate_silver_quality(events[0], reference_now=ref)
    assert valid_res.is_valid is True

    bad_res = validate_silver_quality(events[3], reference_now=ref)
    assert bad_res.is_valid is False
    assert "MISSING_COORDINATES" in bad_res.reasons

    impossible = events[0].model_copy(update={"speed_mps": 99.0, "odometer_m": -5})
    imp_res = validate_silver_quality(impossible, reference_now=ref)
    assert imp_res.is_valid is False
    assert "SPEED_OUT_OF_BOUNDS" in imp_res.reasons
    assert "NEGATIVE_ODOMETER" in imp_res.reasons


def test_simulator_generates_chaos_and_duplicates() -> None:
    """Test that the simulator injects duplicates, offline replays and corrupt sensor values."""
    events = list(
        stream_simulated_helsinki_fleet(
            num_vehicles=10,
            total_events=120,
            duplicate_rate=0.1,
            offline_replay_rate=0.15,
            corrupt_rate=0.1,
            seed=7,
        )
    )
    assert len(events) == 120
    unique_ids = {e.event_id for e in events}
    assert len(unique_ids) < len(events)
    assert any(e.is_offline_replay for e in events)
    assert any(not validate_silver_quality(e).is_valid for e in events)
