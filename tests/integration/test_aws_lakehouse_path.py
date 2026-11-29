from __future__ import annotations

import gzip
import io
import json
from pathlib import Path

import pyarrow.parquet as pq

from fleet_telemetry.bridge.sources import stream_fixture_file, stream_simulated_helsinki_fleet
from fleet_telemetry.config import get_settings
from fleet_telemetry.lakehouse.silver_curation import QUARANTINE_SCHEMA, SILVER_SCHEMA
from fleet_telemetry.lambdas import lakehouse_curator
from fleet_telemetry.lambdas.twin_repository import DeviceTwinRepository
from fleet_telemetry.local_runtime import api_server
from fleet_telemetry.local_runtime.stream_worker import FirehoseBuffer, LocalStreamWorker
from tests.conftest import BUCKET, AwsEnv, DummyLambdaContext

FIXTURE_PATH = Path(__file__).parents[1] / "fixtures" / "hsl_sample_events.jsonl"


def _list_keys(s3: object, prefix: str) -> list[str]:
    """List object keys under a prefix of the test bucket.

    Args:
        s3: boto3 S3 client backed by moto.
        prefix: Key prefix.

    Returns:
        The matching keys, sorted.
    """
    resp = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix)  # type: ignore[attr-defined]
    return sorted(o["Key"] for o in resp.get("Contents", []))


def _s3_event(key: str) -> dict[str, object]:
    """Build an S3 ``ObjectCreated`` notification for one object in the test bucket.

    Args:
        key: Object key, as S3 would send it.

    Returns:
        The notification event.
    """
    return {"Records": [{"s3": {"bucket": {"name": BUCKET}, "object": {"key": key}}}]}


def test_curator_lambda_is_idempotent_and_reconciles(aws_env: AwsEnv, lambda_ctx: DummyLambdaContext) -> None:
    """Test that the curator handles undelimited and URL-encoded Bronze input, deduplicates, quarantines, reconciles and is idempotent."""
    events = list(stream_fixture_file(FIXTURE_PATH, refresh_timestamps=True))
    body = "".join(e.to_kinesis_payload() for e in [events[0], *events]) + '{"vehicle_id": 1}'
    key = "bronze/hsl_hfp/dt=2026-06-06/hr=12/fleet-bronze-1-2026-06-06-12-00-00-abc.jsonl.gz"
    aws_env.s3.put_object(Bucket=BUCKET, Key=key, Body=gzip.compress(body.encode()))  # type: ignore[attr-defined]

    encoded_key = key.replace("=", "%3D")
    result = lakehouse_curator.lambda_handler(_s3_event(encoded_key), lambda_ctx)
    curated = result["curated"][0]
    assert curated["silver_valid"] == 4
    assert curated["quarantined"] == 1
    assert curated["duplicates_removed"] == 1
    assert curated["contract_rejected"] == 1

    silver_keys = _list_keys(aws_env.s3, "silver/telemetry/")
    quarantine_keys = _list_keys(aws_env.s3, "quarantine/telemetry/")
    assert len(silver_keys) == 1 and len(quarantine_keys) == 1
    assert len(_list_keys(aws_env.s3, "quarantine/contract_errors/")) == 1

    silver = pq.read_table(io.BytesIO(aws_env.s3.get_object(Bucket=BUCKET, Key=silver_keys[0])["Body"].read()))  # type: ignore[attr-defined]
    assert silver.schema.equals(SILVER_SCHEMA)
    quarantine = pq.read_table(io.BytesIO(aws_env.s3.get_object(Bucket=BUCKET, Key=quarantine_keys[0])["Body"].read()))  # type: ignore[attr-defined]
    assert quarantine.schema.equals(QUARANTINE_SCHEMA)
    assert quarantine.column("quarantine_reasons").to_pylist() == [["MISSING_COORDINATES"]]

    lakehouse_curator.lambda_handler(_s3_event(key), lambda_ctx)
    assert _list_keys(aws_env.s3, "silver/telemetry/") == silver_keys


def test_curator_ignores_non_bronze_objects(aws_env: AwsEnv, lambda_ctx: DummyLambdaContext) -> None:
    """Test that the curator ignores objects outside the Bronze prefix."""
    assert lakehouse_curator.lambda_handler(_s3_event("bronze/errors/x.gz"), lambda_ctx) == {"curated": []}


def test_local_api_and_stream_worker_run_the_aws_flow(aws_env: AwsEnv) -> None:
    """Bridge payload -> API GW emulator -> Kinesis -> twin consumer + Firehose -> curator -> Silver."""
    events = list(stream_simulated_helsinki_fleet(num_vehicles=6, total_events=80, seed=3))
    body = json.dumps({"events": [e.model_dump(mode="json") for e in events]})

    status, _, resp_body = api_server.invoke("POST", "/v1/telemetry/batch", body)
    assert status == 202, resp_body
    assert json.loads(resp_body)["accepted"] == 80

    worker = LocalStreamWorker(
        get_settings(),
        kinesis=aws_env.kinesis,
        s3=aws_env.s3,
        sqs=aws_env.sqs,
        firehose_buffer=FirehoseBuffer(max_age_sec=3600),
    )
    assert worker.poll_kinesis_once() == 80
    bronze_key = worker.run_cycle(force_flush=True)
    assert bronze_key is not None and bronze_key.startswith("bronze/hsl_hfp/dt=")

    repo = DeviceTwinRepository(table_name="fleet_device_twin", region_name="eu-west-1")
    vehicle_ids = sorted({e.vehicle_id for e in events})
    twins = [t for t in (repo.get_vehicle_twin(v) for v in vehicle_ids) if t is not None]
    assert len(twins) == 6

    assert worker.stats["silver_rows"] > 0
    assert _list_keys(aws_env.s3, "silver/telemetry/")

    status, _, twin_body = api_server.invoke("GET", f"/v1/vehicles/{twins[0]['vehicle_id']}/twin", None)
    assert status == 200
    assert json.loads(twin_body)["twin"]["vehicle_id"] == twins[0]["vehicle_id"]
    assert api_server.invoke("GET", "/v1/unknown", None)[0] == 404
