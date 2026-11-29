from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from pydantic import ValidationError

from fleet_telemetry.bridge.sinks import KinesisDirectSink
from fleet_telemetry.contracts.events import BatchTelemetryRequest, TelemetryEventV1
from fleet_telemetry.lambdas.twin_repository import DeviceTwinRepository

logger = Logger(service="fleet-ingest-api")
tracer = Tracer(service="fleet-ingest-api", disabled=os.environ.get("AWS_EXECUTION_ENV") is None)
metrics = Metrics(namespace="FleetTelemetryPlatform", service="fleet-ingest-api")

_kinesis_sink: KinesisDirectSink | None = None
_twin_repo: DeviceTwinRepository | None = None


def _get_kinesis_sink() -> KinesisDirectSink:
    """Return the Kinesis sink, creating it on first use and reusing it across invocations.

    Returns:
        Sink configured from ``KINESIS_STREAM_NAME``, ``AWS_REGION`` and ``AWS_ENDPOINT_URL``.
    """
    global _kinesis_sink
    if _kinesis_sink is None:
        stream_name = os.environ.get("KINESIS_STREAM_NAME", "fleet-telemetry-stream")
        region = os.environ.get("AWS_REGION", "eu-west-1")
        endpoint = os.environ.get("AWS_ENDPOINT_URL")
        _kinesis_sink = KinesisDirectSink(
            stream_name=stream_name,
            region_name=region,
            endpoint_url=endpoint,
        )
    return _kinesis_sink


def _get_twin_repo() -> DeviceTwinRepository:
    """Return the device twin repository, creating it on first use.

    Returns:
        Repository configured from ``DYNAMODB_TABLE_NAME``, ``AWS_REGION`` and ``AWS_ENDPOINT_URL``.
    """
    global _twin_repo
    if _twin_repo is None:
        table_name = os.environ.get("DYNAMODB_TABLE_NAME", "fleet_device_twin")
        region = os.environ.get("AWS_REGION", "eu-west-1")
        endpoint = os.environ.get("AWS_ENDPOINT_URL")
        _twin_repo = DeviceTwinRepository(
            table_name=table_name,
            region_name=region,
            endpoint_url=endpoint,
        )
    return _twin_repo


def reset_clients() -> None:
    """Reset module-level AWS clients (used by automated tests)."""
    global _kinesis_sink, _twin_repo
    _kinesis_sink = None
    _twin_repo = None


def _json_response(status_code: int, body: dict[str, Any]) -> dict[str, Any]:
    """Build an API Gateway proxy response with a JSON body.

    Args:
        status_code: HTTP status code.
        body: Response payload.

    Returns:
        The proxy response dictionary.
    """
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _extract_method_and_path(event: dict[str, Any]) -> tuple[str, str]:
    """Read the HTTP method and path from an API Gateway event.

    Supports both HTTP API (payload v2.0) and REST API (v1.0) proxy events.

    Args:
        event: API Gateway proxy event.

    Returns:
        The upper-case method and the request path.
    """
    if "requestContext" in event and "http" in event["requestContext"]:
        http_ctx = event["requestContext"]["http"]
        return str(http_ctx.get("method", "")).upper(), str(http_ctx.get("path", ""))
    return str(event.get("httpMethod", "")).upper(), str(event.get("path", ""))


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics(capture_cold_start_metric=True)
def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Main Lambda entrypoint handling HTTP API v2 / REST API v1 proxy events."""
    method, path = _extract_method_and_path(event)
    path_params: dict[str, str] = event.get("pathParameters") or {}

    if method == "GET" and path.endswith("/health"):
        return _json_response(200, {"status": "ok", "service": "fleet-ingest-api"})

    if method == "POST" and path.endswith("/v1/telemetry"):
        return _handle_ingest_single(event.get("body") or "")

    if method == "POST" and path.endswith("/v1/telemetry/batch"):
        return _handle_ingest_batch(event.get("body") or "")

    if method == "GET" and "/v1/vehicles/" in path and path.endswith("/twin"):
        vehicle_id = path_params.get("vehicle_id") or path.split("/v1/vehicles/")[1].split("/twin")[0]
        return _handle_get_twin(vehicle_id)

    if method == "GET" and "/v1/fleets/" in path and path.endswith("/vehicles"):
        operator_id = path_params.get("operator_id") or path.split("/v1/fleets/")[1].split("/vehicles")[0]
        return _handle_list_fleet(operator_id)

    return _json_response(404, {"error": "ROUTE_NOT_FOUND", "method": method, "path": path})


def _handle_ingest_single(raw_body: str) -> dict[str, Any]:
    """Validate one telemetry event and put it on the Kinesis stream.

    Args:
        raw_body: JSON request body.

    Returns:
        400 if the contract check fails, 503 if Kinesis throttled the event, otherwise an accepted response.
    """
    try:
        event_obj = TelemetryEventV1.model_validate_json(raw_body)
    except ValidationError as exc:
        metrics.add_metric(name="ContractValidationFailures", unit=MetricUnit.Count, value=1)
        logger.warning("Single telemetry contract validation failed", extra={"errors": exc.errors()})
        return _json_response(400, {"error": "CONTRACT_VALIDATION_FAILED", "details": exc.errors()})

    result = _get_kinesis_sink().send_batch([event_obj])
    metrics.add_metric(name="EventsIngested", unit=MetricUnit.Count, value=result["accepted"])
    if result["failed"] > 0:
        metrics.add_metric(name="KinesisPutFailures", unit=MetricUnit.Count, value=result["failed"])
        return _json_response(503, {"error": "STREAM_THROTTLED", "accepted": result["accepted"], "failed": result["failed"]})

    return _json_response(202, {"status": "accepted", "event_id": event_obj.event_id, "partition_key": event_obj.vehicle_id})


def _handle_ingest_batch(raw_body: str) -> dict[str, Any]:
    """Validate a telemetry batch and put it on the Kinesis stream.

    Args:
        raw_body: JSON body of a ``BatchTelemetryRequest``.

    Returns:
        400 if the contract check fails, 207 with counts if Kinesis throttled part of the batch,
        otherwise an accepted response.
    """
    try:
        batch = BatchTelemetryRequest.model_validate_json(raw_body)
    except ValidationError as exc:
        metrics.add_metric(name="ContractValidationFailures", unit=MetricUnit.Count, value=1)
        logger.warning("Batch telemetry contract validation failed", extra={"error_count": len(exc.errors())})
        return _json_response(400, {"error": "CONTRACT_VALIDATION_FAILED", "details": exc.errors()[:10]})

    result = _get_kinesis_sink().send_batch(batch.events)
    metrics.add_metric(name="EventsIngested", unit=MetricUnit.Count, value=result["accepted"])
    if result["failed"] > 0:
        metrics.add_metric(name="KinesisPutFailures", unit=MetricUnit.Count, value=result["failed"])
        return _json_response(207, {"status": "partial_failure", **result})

    return _json_response(202, {"status": "accepted", **result})


def _handle_get_twin(vehicle_id: str) -> dict[str, Any]:
    """Look up one vehicle's device twin.

    Args:
        vehicle_id: Operator-qualified vehicle id.

    Returns:
        200 with the twin, 404 if the vehicle is unknown, or 500 on a DynamoDB error.
    """
    try:
        twin = _get_twin_repo().get_vehicle_twin(vehicle_id)
    except Exception:
        logger.exception("DynamoDB error retrieving vehicle twin", extra={"vehicle_id": vehicle_id})
        return _json_response(500, {"error": "INTERNAL_STORAGE_ERROR"})

    if twin is None:
        return _json_response(404, {"error": "VEHICLE_NOT_FOUND", "vehicle_id": vehicle_id})
    return _json_response(200, {"twin": twin})


def _handle_list_fleet(operator_id: str) -> dict[str, Any]:
    """List the device twins of one operator's vehicles.

    Args:
        operator_id: HSL operator code.

    Returns:
        200 with the vehicles and their count, or 500 on a DynamoDB error.
    """
    try:
        vehicles = _get_twin_repo().list_operator_vehicles(operator_id)
    except Exception:
        logger.exception("DynamoDB error listing fleet vehicles", extra={"operator_id": operator_id})
        return _json_response(500, {"error": "INTERNAL_STORAGE_ERROR"})

    return _json_response(200, {"operator_id": operator_id, "count": len(vehicles), "vehicles": vehicles})
