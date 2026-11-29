"""Kinesis consumer Lambda updating the DynamoDB Single-Table Device Twin.

Reliability patterns implemented:
  - Partial batch failure reporting (`ReportBatchItemFailures`) so a single poison pill
    never stalls an entire Kinesis shard.
  - Poison-pill routing to an SQS Dead-Letter Queue (DLQ) with structured error metadata.
  - Conditional monotonic timestamp writes so late offline edge replays never overwrite
    newer live device-twin state.
  - Structured JSON logging, X-Ray tracing, and EMF metrics via AWS Lambda Powertools.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from pydantic import ValidationError

from fleet_telemetry.contracts.events import TelemetryEventV1
from fleet_telemetry.lambdas.twin_repository import DeviceTwinRepository

logger = Logger(service="fleet-twin-consumer")
tracer = Tracer(service="fleet-twin-consumer", disabled=os.environ.get("AWS_EXECUTION_ENV") is None)
metrics = Metrics(namespace="FleetTelemetryPlatform", service="fleet-twin-consumer")

_twin_repo: DeviceTwinRepository | None = None
_sqs_client: Any | None = None


def _get_twin_repo() -> DeviceTwinRepository:
    global _twin_repo
    if _twin_repo is None:
        _twin_repo = DeviceTwinRepository(
            table_name=os.environ.get("DYNAMODB_TABLE_NAME", "fleet_device_twin"),
            region_name=os.environ.get("AWS_REGION", "eu-west-1"),
            endpoint_url=os.environ.get("AWS_ENDPOINT_URL"),
        )
    return _twin_repo


def _get_sqs_client() -> Any:
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client(
            "sqs",
            region_name=os.environ.get("AWS_REGION", "eu-west-1"),
            endpoint_url=os.environ.get("AWS_ENDPOINT_URL"),
        )
    return _sqs_client


def reset_clients() -> None:
    """Reset cached boto3 clients (for unit/integration tests)."""
    global _twin_repo, _sqs_client
    _twin_repo = None
    _sqs_client = None


def _send_to_dlq(raw_record: dict[str, Any], error_type: str, error_detail: str) -> bool:
    dlq_url = os.environ.get("SQS_DLQ_URL")
    if not dlq_url:
        return False

    envelope = {
        "error_type": error_type,
        "error_detail": error_detail,
        "sequence_number": raw_record.get("kinesis", {}).get("sequenceNumber"),
        "partition_key": raw_record.get("kinesis", {}).get("partitionKey"),
        "raw_data_b64": raw_record.get("kinesis", {}).get("data"),
    }
    try:
        _get_sqs_client().send_message(QueueUrl=dlq_url, MessageBody=json.dumps(envelope))
    except Exception:
        # DLQ unavailable: report the record as failed so Lambda retries / bisects it
        # instead of crashing the whole batch or silently dropping the poison pill.
        logger.exception("Failed to route poison pill to DLQ", extra={"sequence_number": envelope["sequence_number"]})
        return False
    metrics.add_metric(name="PoisonPillsRoutedToDLQ", unit=MetricUnit.Count, value=1)
    return True


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, list[dict[str, str]]]:
    """Process a Kinesis batch and return `batchItemFailures` for transient errors only."""
    batch_item_failures: list[dict[str, str]] = []
    repo = _get_twin_repo()

    for record in event.get("Records", []):
        seq_num = str(record.get("kinesis", {}).get("sequenceNumber", ""))
        raw_b64 = record.get("kinesis", {}).get("data", "")

        # 1. Decode & validate contract (permanent errors go to DLQ, NOT retried forever)
        try:
            decoded_bytes = base64.b64decode(raw_b64)
            telemetry = TelemetryEventV1.model_validate_json(decoded_bytes.decode("utf-8"))
        except (ValueError, ValidationError, UnicodeDecodeError) as exc:
            logger.error(
                "Poison pill telemetry record routed to DLQ",
                extra={"sequence_number": seq_num, "error": str(exc)},
            )
            routed = _send_to_dlq(record, error_type="CONTRACT_ERROR", error_detail=str(exc))
            if not routed:
                batch_item_failures.append({"itemIdentifier": seq_num})
            continue

        # 2. Monotonic upsert into DynamoDB Single-Table Device Twin (transient errors retried)
        try:
            outcome = repo.upsert_vehicle_twin(telemetry)
            if outcome["updated"]:
                metrics.add_metric(name="TwinUpdatesApplied", unit=MetricUnit.Count, value=1)
            else:
                metrics.add_metric(name="StaleEventsSkipped", unit=MetricUnit.Count, value=1)
            if outcome["alerts_written"] > 0:
                metrics.add_metric(
                    name="OperationalAlertsWritten",
                    unit=MetricUnit.Count,
                    value=outcome["alerts_written"],
                )
        except Exception:
            logger.exception(
                "Transient failure writing vehicle twin; marking for partial batch retry",
                extra={"sequence_number": seq_num, "vehicle_id": telemetry.vehicle_id},
            )
            metrics.add_metric(name="TwinWriteTransientErrors", unit=MetricUnit.Count, value=1)
            batch_item_failures.append({"itemIdentifier": seq_num})

    return {"batchItemFailures": batch_item_failures}
