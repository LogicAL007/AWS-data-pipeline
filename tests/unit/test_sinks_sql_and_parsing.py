from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any

import httpx

from fleet_telemetry.bridge.sinks import HttpApiGatewaySink, KinesisDirectSink
from fleet_telemetry.bridge.sources import stream_simulated_helsinki_fleet
from fleet_telemetry.lakehouse.clickhouse_schema import (
    DEFAULT_SCHEMA_DIR,
    render_sql_template,
    split_sql_statements,
)
from fleet_telemetry.lakehouse.silver_curation import parse_bronze_payload
from fleet_telemetry.local_runtime.api_server import build_apigw_v2_event


class FakeKinesis:
    """Throttles the first record of every first attempt; records call sizes."""

    def __init__(self) -> None:
        """Start with no recorded ``PutRecords`` calls."""
        self.calls: list[int] = []

    def put_records(self, StreamName: str, Records: list[dict[str, Any]]) -> dict[str, Any]:  # noqa: N803 (boto3 kwargs)
        """Record the call and throttle the first record of every odd-numbered call.

        Args:
            StreamName: Target stream (ignored).
            Records: Records to put.

        Returns:
            A ``PutRecords`` response with one throttled record on odd calls.
        """
        self.calls.append(len(Records))
        throttle_first = len(self.calls) % 2 == 1
        results = [
            {"ErrorCode": "ProvisionedThroughputExceededException"} if (i == 0 and throttle_first) else {"SequenceNumber": "1"}
            for i in range(len(Records))
        ]
        return {"FailedRecordCount": 1 if throttle_first else 0, "Records": results}


def test_kinesis_sink_chunks_to_500_and_retries_throttled_records() -> None:
    """Test that the Kinesis sink sends chunks of 500 and retries only the throttled records."""
    events = list(stream_simulated_helsinki_fleet(num_vehicles=50, total_events=1200, duplicate_rate=0.0))
    fake = FakeKinesis()
    sink = KinesisDirectSink("s", kinesis_client=fake, base_backoff_sec=0.0)
    res = sink.send_batch(events)
    assert res == {"accepted": 1200, "failed": 0}
    assert fake.calls == [500, 1, 500, 1, 200, 1]


def test_http_sink_counts_partial_failures() -> None:
    """Test that the HTTP sink adds up the accepted and failed counts from 207 responses."""
    def handler(request: httpx.Request) -> httpx.Response:
        """Answer every batch with a 207 that reports two failed events.

        Args:
            request: Batch request from the sink.

        Returns:
            A partial-failure response.
        """
        n = len(json.loads(request.content)["events"])
        return httpx.Response(207, json={"status": "partial_failure", "accepted": n - 2, "failed": 2})

    sink = HttpApiGatewaySink("http://api.local")
    sink._client = httpx.Client(transport=httpx.MockTransport(handler))
    events = list(stream_simulated_helsinki_fleet(num_vehicles=5, total_events=20, duplicate_rate=0.0))
    assert sink.send_batch(events) == {"accepted": 18, "failed": 2}


def test_parse_bronze_handles_ndjson_concatenated_and_garbage() -> None:
    """Test that Bronze parsing handles NDJSON, concatenated JSON, garbage lines and both gzip and plain input."""
    events = list(stream_simulated_helsinki_fleet(num_vehicles=3, total_events=6, duplicate_rate=0.0, corrupt_rate=0.0))
    payloads = [e.to_kinesis_payload() for e in events]
    raw = ("\n".join(payloads[:3]) + "\n" + "".join(payloads[3:]) + "\n{not json\n").encode()

    parsed = parse_bronze_payload(gzip.compress(raw))
    assert [e.event_id for e in parsed.events] == [e.event_id for e in events]
    assert len(parsed.rejects) == 1 and parsed.total == 7
    assert parse_bronze_payload(raw).total == 7


def test_schema_files_split_into_statements() -> None:
    """Test that the ClickHouse schema file renders and splits into statements."""
    rendered = render_sql_template((DEFAULT_SCHEMA_DIR / "01_schema.sql").read_text(), "fleet_analytics_dev")
    statements = split_sql_statements(rendered)
    assert statements[0] == "CREATE DATABASE IF NOT EXISTS fleet_analytics_dev"
    assert "{{" not in rendered
    assert all(";" not in s.splitlines()[-1] for s in statements)
    assert sum(s.startswith("CREATE MATERIALIZED VIEW") for s in statements) == 2



def test_api_route_mapping_matches_terraform_routes() -> None:
    """Test that the local API routes match the API Gateway routes in Terraform."""
    tf = (Path(__file__).parents[2] / "infra/terraform/modules/compute/main.tf").read_text()
    for route in ["GET /v1/health", "POST /v1/telemetry", "POST /v1/telemetry/batch",
                  "GET /v1/vehicles/{vehicle_id}/twin", "GET /v1/fleets/{operator_id}/vehicles"]:
        assert f'"{route}"' in tf

    event = build_apigw_v2_event("GET", "/v1/vehicles/22:1281/twin?x=1", None)
    assert event is not None and event["pathParameters"] == {"vehicle_id": "22:1281"}
    assert build_apigw_v2_event("POST", "/v1/health", None) is None
