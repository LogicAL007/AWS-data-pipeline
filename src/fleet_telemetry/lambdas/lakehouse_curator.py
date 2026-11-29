"""S3-triggered Lambda curating each Firehose Bronze object into Silver + Quarantine Parquet.

Trigger: S3 `ObjectCreated` on `bronze/hsl_hfp/` (Firehose GZIP NDJSON, one object per buffer).
Output:  `silver/telemetry/dt=<event date>/part-<id>.parquet`
         `quarantine/telemetry/dt=<event date>/quarantine-<id>.parquet`
         `quarantine/contract_errors/dt=<today>/rejects-<id>.jsonl.gz`

`<id>` is derived from the Bronze key, so S3 at-least-once notifications and Lambda async retries
overwrite the same files instead of duplicating data. Failures raise, so Lambda retries the event
and finally routes it to the curator on-failure SQS destination (see Terraform `compute` module).
ClickHouse then pulls new Silver files (Airflow fleet_lakehouse_ingest, airflow/include/sql/clickhouse/fleet_ingester/*.sql).
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import unquote_plus

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

from fleet_telemetry.lakehouse.silver_curation import BRONZE_PREFIX, curate_s3_bronze_object

logger = Logger(service="fleet-lakehouse-curator")
tracer = Tracer(service="fleet-lakehouse-curator", disabled=os.environ.get("AWS_EXECUTION_ENV") is None)
metrics = Metrics(namespace="FleetTelemetryPlatform", service="fleet-lakehouse-curator")

_s3_client: Any | None = None


def _get_s3() -> Any:
    global _s3_client
    if _s3_client is None:
        _s3_client = boto3.client(
            "s3",
            region_name=os.environ.get("AWS_REGION", "eu-west-1"),
            endpoint_url=os.environ.get("AWS_ENDPOINT_URL"),
        )
    return _s3_client


def reset_clients() -> None:
    """Reset cached boto3 clients (for tests)."""
    global _s3_client
    _s3_client = None


def _bronze_objects(event: dict[str, Any]) -> list[tuple[str, str]]:
    objects: list[tuple[str, str]] = []
    for record in event.get("Records", []):
        s3_info = record.get("s3", {})
        bucket = s3_info.get("bucket", {}).get("name")
        key = s3_info.get("object", {}).get("key")
        if not bucket or not key:
            continue
        key = unquote_plus(key)  # S3 notifications URL-encode object keys
        if key.startswith(f"{BRONZE_PREFIX}/"):
            objects.append((bucket, key))
        else:
            logger.info("Ignoring non-Bronze object", extra={"key": key})
    return objects


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Curate every Bronze object referenced by an S3 notification event."""
    results: list[dict[str, Any]] = []
    for bucket, key in _bronze_objects(event):
        report = curate_s3_bronze_object(_get_s3(), bucket, key)
        metrics.add_metric(name="BronzeRecordsRead", unit=MetricUnit.Count, value=report.bronze_total)
        metrics.add_metric(name="SilverRecordsWritten", unit=MetricUnit.Count, value=report.silver_valid)
        metrics.add_metric(name="RecordsQuarantined", unit=MetricUnit.Count, value=report.quarantined)
        metrics.add_metric(name="DuplicatesRemoved", unit=MetricUnit.Count, value=report.duplicates_removed)
        metrics.add_metric(name="ContractRejects", unit=MetricUnit.Count, value=report.contract_rejected)
        logger.info(
            "Curated Bronze object",
            extra={
                "key": key,
                "bronze_total": report.bronze_total,
                "silver_valid": report.silver_valid,
                "quarantined": report.quarantined,
                "duplicates_removed": report.duplicates_removed,
                "contract_rejected": report.contract_rejected,
            },
        )
        results.append(
            {
                "key": key,
                "silver_valid": report.silver_valid,
                "quarantined": report.quarantined,
                "duplicates_removed": report.duplicates_removed,
                "contract_rejected": report.contract_rejected,
                "silver_files": list(report.silver_files),
                "quarantine_files": list(report.quarantine_files),
            }
        )
    return {"curated": results}
