"""Local stream worker emulating the AWS managed integrations (`fleet-local-worker`).

Per poll cycle it:
  1. Reads each Kinesis shard (LocalStack) and invokes `twin_consumer.lambda_handler` with a
     Kinesis event — emulating the event source mapping, including partial-batch retries
     (`ReportBatchItemFailures`, `maximum_retry_attempts`) and the on-failure SQS destination.
  2. Buffers the same records with a newline delimiter and flushes GZIP objects to
     `s3://<bucket>/bronze/hsl_hfp/dt=YYYY-MM-DD/hr=HH/` — emulating Firehose.
  3. Invokes `lakehouse_curator.lambda_handler` with an S3 ObjectCreated event for each flushed
     object — emulating the S3 bucket notification.
S3 Silver -> ClickHouse loading is not emulated here: Airflow owns it, locally and in AWS
(airflow/dags/fleet_lakehouse_ingest.py).
"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fleet_telemetry.config import Settings, configure_logging, get_settings
from fleet_telemetry.lakehouse.silver_curation import BRONZE_PREFIX
from fleet_telemetry.lambdas import lakehouse_curator, twin_consumer
from fleet_telemetry.local_runtime import LocalLambdaContext

logger = logging.getLogger(__name__)


@dataclass
class FirehoseBuffer:
    """Size/interval-based buffer mirroring Firehose `buffering_size` / `buffering_interval`."""

    max_bytes: int = 1024 * 1024
    max_age_sec: float = 15.0
    records: list[bytes] = field(default_factory=list)
    size: int = 0
    opened_at: float = field(default_factory=time.monotonic)

    def add(self, data: bytes) -> None:
        if not self.records:
            self.opened_at = time.monotonic()
        record = data if data.endswith(b"\n") else data + b"\n"  # AppendDelimiterToRecord
        self.records.append(record)
        self.size += len(record)

    def should_flush(self) -> bool:
        return bool(self.records) and (
            self.size >= self.max_bytes or time.monotonic() - self.opened_at >= self.max_age_sec
        )

    def drain(self) -> bytes:
        payload = b"".join(self.records)
        self.records, self.size = [], 0
        return payload


class LocalStreamWorker:
    def __init__(
        self,
        settings: Settings,
        kinesis: Any,
        s3: Any,
        sqs: Any | None = None,
        firehose_buffer: FirehoseBuffer | None = None,
        max_retry_attempts: int = 3,
        batch_size: int = 100,
        starting_position: str = "TRIM_HORIZON",
    ) -> None:
        self._settings = settings
        self._kinesis = kinesis
        self._s3 = s3
        self._sqs = sqs
        self._buffer = firehose_buffer or FirehoseBuffer()
        self._max_retry_attempts = max_retry_attempts
        self._batch_size = batch_size
        self._starting_position = starting_position
        self._iterators: dict[str, str] = {}
        self.stats = {"kinesis_records": 0, "bronze_objects": 0, "silver_rows": 0, "dlq_records": 0}

    # ---------------------------------------------------------------- Kinesis -> twin consumer
    def _init_iterators(self) -> None:
        shards = self._kinesis.list_shards(StreamName=self._settings.kinesis_stream_name)["Shards"]
        for shard in shards:
            shard_id = shard["ShardId"]
            if shard_id not in self._iterators:
                self._iterators[shard_id] = self._kinesis.get_shard_iterator(
                    StreamName=self._settings.kinesis_stream_name,
                    ShardId=shard_id,
                    ShardIteratorType=self._starting_position,
                )["ShardIterator"]

    @staticmethod
    def _to_lambda_record(record: dict[str, Any], shard_id: str) -> dict[str, Any]:
        return {
            "eventSource": "aws:kinesis",
            "eventID": f"{shard_id}:{record['SequenceNumber']}",
            "kinesis": {
                "sequenceNumber": record["SequenceNumber"],
                "partitionKey": record["PartitionKey"],
                "data": base64.b64encode(record["Data"]).decode("ascii"),
            },
        }

    def _invoke_twin_consumer(self, lambda_records: list[dict[str, Any]]) -> None:
        pending = lambda_records
        for attempt in range(self._max_retry_attempts + 1):
            ctx = LocalLambdaContext(function_name="fleet-local-twin-consumer", aws_request_id=uuid.uuid4().hex)
            resp = twin_consumer.lambda_handler({"Records": pending}, ctx)
            failed_ids = {f["itemIdentifier"] for f in resp.get("batchItemFailures", [])}
            if not failed_ids:
                return
            # ReportBatchItemFailures semantics: retry from the first failed sequence number
            first_failed = min(
                i for i, r in enumerate(pending) if r["kinesis"]["sequenceNumber"] in failed_ids
            )
            pending = pending[first_failed:]
            logger.warning("Twin consumer reported %d failures (attempt %d)", len(failed_ids), attempt + 1)
        self._send_to_failure_destination(pending)

    def _send_to_failure_destination(self, records: list[dict[str, Any]]) -> None:
        if self._sqs is None or not self._settings.sqs_dlq_url:
            logger.error("Dropping %d records after retries: no DLQ configured", len(records))
            return
        for rec in records:
            self._sqs.send_message(
                QueueUrl=self._settings.sqs_dlq_url,
                MessageBody=json.dumps(
                    {
                        "error_type": "RETRIES_EXHAUSTED",
                        "sequence_number": rec["kinesis"]["sequenceNumber"],
                        "partition_key": rec["kinesis"]["partitionKey"],
                        "raw_data_b64": rec["kinesis"]["data"],
                    }
                ),
            )
        self.stats["dlq_records"] += len(records)

    def poll_kinesis_once(self) -> int:
        self._init_iterators()
        total = 0
        for shard_id, iterator in list(self._iterators.items()):
            resp = self._kinesis.get_records(ShardIterator=iterator, Limit=self._batch_size)
            self._iterators[shard_id] = resp["NextShardIterator"]
            records = resp.get("Records", [])
            if not records:
                continue
            self._invoke_twin_consumer([self._to_lambda_record(r, shard_id) for r in records])
            for r in records:
                self._buffer.add(r["Data"])
            total += len(records)
        self.stats["kinesis_records"] += total
        return total

    # ---------------------------------------------------------------- Firehose -> S3 -> curator
    def flush_bronze(self, force: bool = False) -> str | None:
        if not (self._buffer.should_flush() or (force and self._buffer.records)):
            return None
        now = datetime.now(UTC)
        key = (
            f"{BRONZE_PREFIX}/dt={now:%Y-%m-%d}/hr={now:%H}/"
            f"fleet-local-bronze-{now:%Y-%m-%d-%H-%M-%S}-{uuid.uuid4().hex[:8]}.jsonl.gz"
        )
        self._s3.put_object(
            Bucket=self._settings.s3_lakehouse_bucket,
            Key=key,
            Body=gzip.compress(self._buffer.drain()),
        )
        self.stats["bronze_objects"] += 1
        s3_event = {
            "Records": [
                {
                    "eventSource": "aws:s3",
                    "eventName": "ObjectCreated:Put",
                    "s3": {"bucket": {"name": self._settings.s3_lakehouse_bucket}, "object": {"key": key}},
                }
            ]
        }
        ctx = LocalLambdaContext(function_name="fleet-local-lakehouse-curator", aws_request_id=uuid.uuid4().hex)
        result = lakehouse_curator.lambda_handler(s3_event, ctx)
        self.stats["silver_rows"] += sum(r["silver_valid"] for r in result["curated"])
        return key

    def run_cycle(self, force_flush: bool = False) -> str | None:
        """Poll Kinesis once and flush Bronze if the Firehose buffer is due (or forced)."""
        self.poll_kinesis_once()
        return self.flush_bronze(force=force_flush)


def _wait_for_stream(kinesis: Any, stream_name: str, timeout_sec: float = 120.0) -> None:
    deadline = time.monotonic() + timeout_sec
    while True:
        try:
            status = kinesis.describe_stream_summary(StreamName=stream_name)["StreamDescriptionSummary"]["StreamStatus"]
            if status == "ACTIVE":
                return
        except Exception as exc:
            if time.monotonic() > deadline:
                raise RuntimeError(f"Kinesis stream {stream_name} not available") from exc
        if time.monotonic() > deadline:
            raise RuntimeError(f"Kinesis stream {stream_name} not ACTIVE")
        time.sleep(2)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fleet-local-worker", description="Local AWS managed-integration emulator.")
    parser.add_argument("--poll-interval-sec", type=float, default=1.0)
    parser.add_argument("--firehose-interval-sec", type=float, default=15.0)
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings)
    kinesis = settings.aws_client("kinesis")
    s3 = settings.aws_client("s3")
    sqs = settings.aws_client("sqs")
    _wait_for_stream(kinesis, settings.kinesis_stream_name)

    worker = LocalStreamWorker(
        settings,
        kinesis=kinesis,
        s3=s3,
        sqs=sqs,
        firehose_buffer=FirehoseBuffer(max_age_sec=args.firehose_interval_sec),
    )
    logger.info("Local stream worker started (stream=%s, bucket=%s)", settings.kinesis_stream_name, settings.s3_lakehouse_bucket)
    try:
        while True:
            worker.run_cycle()
            time.sleep(args.poll_interval_sec)
    except KeyboardInterrupt:
        worker.flush_bronze(force=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
