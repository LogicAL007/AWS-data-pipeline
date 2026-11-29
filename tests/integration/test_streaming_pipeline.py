from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta

import boto3
import pytest

from fleet_telemetry.contracts.events import TelemetryEventV1, TransportMode, compute_event_id
from fleet_telemetry.lambdas import ingest_api, twin_consumer
from fleet_telemetry.lambdas.twin_repository import DeviceTwinRepository
from tests.conftest import AwsEnv, DummyLambdaContext


def _make_event(
    vehicle_id: str = "22:1281",
    operator_id: str = "22",
    event_ts: datetime | None = None,
    speed_mps: float = 10.0,
    acc: float = 0.2,
    delay_sec: int = -30,
) -> TelemetryEventV1:
    """Build a valid bus telemetry event for the streaming tests.

    Args:
        vehicle_id: Operator-qualified vehicle id.
        operator_id: HSL operator code.
        event_ts: Event time; defaults to 2026-06-06 12:00 UTC.
        speed_mps: Speed in metres per second.
        acc: Acceleration in m/s².
        delay_sec: Schedule delay (negative = late).

    Returns:
        The telemetry event.
    """
    ts = event_ts or datetime(2026, 6, 6, 12, 0, 0, tzinfo=UTC)
    return TelemetryEventV1(
        event_id=compute_event_id(operator_id, vehicle_id, "VP", ts, 10000),
        event_type="VP",
        transport_mode=TransportMode.BUS,
        operator_id=operator_id,
        vehicle_id=vehicle_id,
        route_id="1040",
        route_short_name="40",
        headsign="Elielinaukio",
        event_ts=ts,
        ingested_ts=ts + timedelta(seconds=1),
        latitude=60.1699,
        longitude=24.9384,
        speed_mps=speed_mps,
        acceleration_mps2=acc,
        heading_deg=140,
        odometer_m=10000,
        delay_sec=delay_sec,
        door_open=False,
        location_source="GPS",
    )


def test_end_to_end_ingest_monotonic_twin_and_poison_pill_dlq(
    aws_env: AwsEnv, lambda_ctx: DummyLambdaContext
) -> None:
    """Test ingest through the API Lambda, monotonic twin updates for late replays and DLQ routing of poison pills."""
    dlq_url = aws_env.dlq_url
    ctx = lambda_ctx

    newer_ts = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=1)
    older_ts = newer_ts - timedelta(minutes=4)

    newer_ev = _make_event(event_ts=newer_ts, speed_mps=15.0, acc=-4.2, delay_sec=-720)
    older_replay_ev = _make_event(event_ts=older_ts, speed_mps=2.0, acc=0.0, delay_sec=0)

    api_event = {
        "requestContext": {"http": {"method": "POST", "path": "/v1/telemetry/batch"}},
        "body": json.dumps(
            {"events": [newer_ev.model_dump(mode="json"), older_replay_ev.model_dump(mode="json")]}
        ),
    }
    resp = ingest_api.lambda_handler(api_event, ctx)
    assert resp["statusCode"] == 202
    assert json.loads(resp["body"])["accepted"] == 2

    bad_resp = ingest_api.lambda_handler(
        {
            "requestContext": {"http": {"method": "POST", "path": "/v1/telemetry"}},
            "body": json.dumps({"vehicle_id": "missing-required-fields"}),
        },
        ctx,
    )
    assert bad_resp["statusCode"] == 400

    kinesis_event = {
        "Records": [
            {
                "kinesis": {
                    "sequenceNumber": "1001",
                    "partitionKey": newer_ev.vehicle_id,
                    "data": base64.b64encode(newer_ev.to_kinesis_payload().encode()).decode(),
                }
            },
            {
                "kinesis": {
                    "sequenceNumber": "1002",
                    "partitionKey": older_replay_ev.vehicle_id,
                    "data": base64.b64encode(older_replay_ev.to_kinesis_payload().encode()).decode(),
                }
            },
            {
                "kinesis": {
                    "sequenceNumber": "1003",
                    "partitionKey": "corrupt",
                    "data": base64.b64encode(b"{not-valid-json").decode(),
                }
            },
        ]
    }
    consumer_resp = twin_consumer.lambda_handler(kinesis_event, ctx)
    assert consumer_resp == {"batchItemFailures": []}

    get_resp = ingest_api.lambda_handler(
        {
            "requestContext": {"http": {"method": "GET", "path": "/v1/vehicles/22:1281/twin"}},
            "pathParameters": {"vehicle_id": "22:1281"},
        },
        ctx,
    )
    assert get_resp["statusCode"] == 200
    twin = json.loads(get_resp["body"])["twin"]
    assert twin["speed_mps"] == 15.0
    assert twin["health_status"] == "CRITICAL"
    alert_codes = {a["alert_code"] for a in twin["alerts"]}
    assert {"HARSH_BRAKING", "SEVERE_DELAY"}.issubset(alert_codes)

    fleet_resp = ingest_api.lambda_handler(
        {
            "requestContext": {"http": {"method": "GET", "path": "/v1/fleets/22/vehicles"}},
            "pathParameters": {"operator_id": "22"},
        },
        ctx,
    )
    assert fleet_resp["statusCode"] == 200
    assert json.loads(fleet_resp["body"])["count"] == 1

    sqs = boto3.client("sqs", region_name="eu-west-1")
    msgs = sqs.receive_message(QueueUrl=dlq_url, MaxNumberOfMessages=5).get("Messages", [])
    assert len(msgs) == 1
    dlq_body = json.loads(msgs[0]["Body"])
    assert dlq_body["error_type"] == "CONTRACT_ERROR"
    assert dlq_body["sequence_number"] == "1003"


def test_expired_alerts_hidden(aws_env: AwsEnv, lambda_ctx: DummyLambdaContext) -> None:
    """Alerts older than their 24h TTL are not served even before DynamoDB TTL deletes them."""
    repo = DeviceTwinRepository(table_name="fleet_device_twin", region_name="eu-west-1")
    stale = _make_event(vehicle_id="22:1", event_ts=datetime.now(UTC) - timedelta(days=2), acc=-4.0)
    fresh = _make_event(vehicle_id="40:2", operator_id="40", event_ts=datetime.now(UTC), acc=-4.0)
    repo.upsert_vehicle_twin(stale)
    repo.upsert_vehicle_twin(fresh)

    stale_twin = repo.get_vehicle_twin("22:1")
    assert stale_twin is not None and stale_twin["alerts"] == []

    fresh_twin = repo.get_vehicle_twin("40:2")
    assert fresh_twin is not None
    assert {a["alert_code"] for a in fresh_twin["alerts"]} == {"HARSH_BRAKING"}


def test_dlq_outage_reports_batch_item_failure(
    aws_env: AwsEnv, lambda_ctx: DummyLambdaContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that a record the DLQ cannot accept is reported as a batch item failure."""
    monkeypatch.setenv("SQS_DLQ_URL", "https://sqs.eu-west-1.amazonaws.com/000000000000/does-not-exist")
    twin_consumer.reset_clients()
    event = {
        "Records": [
            {"kinesis": {"sequenceNumber": "9", "partitionKey": "x", "data": base64.b64encode(b"{bad").decode()}}
        ]
    }
    assert twin_consumer.lambda_handler(event, lambda_ctx) == {"batchItemFailures": [{"itemIdentifier": "9"}]}
