from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import boto3
from botocore.exceptions import ClientError

from fleet_telemetry.contracts.events import TelemetryEventV1


def _to_ddb_value(value: Any) -> Any:
    """Convert a value to a type DynamoDB accepts.

    Args:
        value: Attribute value.

    Returns:
        Floats as ``Decimal`` rounded to 6 places; anything else unchanged.
    """
    if isinstance(value, float):
        return Decimal(str(round(value, 6)))
    return value


def build_twin_pk(vehicle_id: str) -> str:
    """Build the partition key of a vehicle's twin item.

    Args:
        vehicle_id: Operator-qualified vehicle id.

    Returns:
        ``VEHICLE#<vehicle_id>``.
    """
    return f"VEHICLE#{vehicle_id}"


def build_operator_gsi_pk(operator_id: str) -> str:
    """Build the GSI partition key that groups vehicles by operator.

    Args:
        operator_id: HSL operator code.

    Returns:
        ``OPERATOR#<operator_id>``.
    """
    return f"OPERATOR#{operator_id}"


class DeviceTwinRepository:
    """Single-table DynamoDB repository with monotonic timestamp protection."""

    def __init__(
        self,
        table_name: str,
        region_name: str = "eu-west-1",
        endpoint_url: str | None = None,
        dynamodb_resource: Any | None = None,
    ) -> None:
        """Open the device twin table.

        Args:
            table_name: DynamoDB table name.
            region_name: AWS region of the table.
            endpoint_url: Optional endpoint override, e.g. LocalStack.
            dynamodb_resource: Optional pre-built boto3 DynamoDB resource; tests pass one.
        """
        resource = dynamodb_resource or boto3.resource(
            "dynamodb",
            region_name=region_name,
            endpoint_url=endpoint_url,
        )
        self._table = resource.Table(table_name)

    def upsert_vehicle_twin(self, event: TelemetryEventV1) -> dict[str, Any]:
        """Atomically update live twin ONLY if incoming `event_ts` is newer than stored state.

        Returns `{"updated": True/False, "alerts_written": int}`.
        """
        event_ts_iso = event.event_ts.astimezone(UTC).isoformat(timespec="milliseconds")
        anomalies = event.detect_anomalies()
        severity_rank = {"CRITICAL": 3, "WARNING": 2, "INFO": 1}
        highest_severity = "OK"
        if anomalies:
            highest_severity = max(anomalies, key=lambda a: severity_rank[a.severity]).severity

        item: dict[str, Any] = {
            "PK": build_twin_pk(event.vehicle_id),
            "SK": "TWIN#LATEST",
            "GSI1PK": build_operator_gsi_pk(event.operator_id),
            "GSI1SK": f"MODE#{event.transport_mode.value}#VEHICLE#{event.vehicle_id}",
            "entity_type": "VEHICLE_TWIN",
            "vehicle_id": event.vehicle_id,
            "operator_id": event.operator_id,
            "transport_mode": event.transport_mode.value,
            "route_id": event.route_id or "",
            "route_short_name": event.route_short_name or "",
            "headsign": event.headsign or "",
            "last_event_id": event.event_id,
            "last_event_ts": event_ts_iso,
            "last_ingested_ts": event.ingested_ts.astimezone(UTC).isoformat(timespec="milliseconds"),
            "health_status": highest_severity,
            "active_alert_codes": [a.alert_code for a in anomalies],
            "location_source": event.location_source or "UNKNOWN",
            "is_offline_replay": event.is_offline_replay,
        }

        optional_fields: dict[str, Any] = {
            "latitude": event.latitude,
            "longitude": event.longitude,
            "speed_mps": event.speed_mps,
            "speed_kph": event.speed_kph,
            "acceleration_mps2": event.acceleration_mps2,
            "heading_deg": event.heading_deg,
            "odometer_m": event.odometer_m,
            "delay_sec": event.delay_sec,
            "door_open": event.door_open,
            "occupancy_level": event.occupancy_level,
        }
        for key, val in optional_fields.items():
            if val is not None:
                item[key] = _to_ddb_value(val)

        updated = False
        try:
            self._table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(last_event_ts) OR last_event_ts < :incoming_ts",
                ExpressionAttributeValues={":incoming_ts": event_ts_iso},
            )
            updated = True
        except ClientError as exc:
            error_code = exc.response.get("Error", {}).get("Code")
            if error_code == "ConditionalCheckFailedException":
                updated = False
            else:
                raise

        alerts_written = 0
        ttl_epoch = int((event.event_ts.astimezone(UTC) + timedelta(hours=24)).timestamp())
        for alert in anomalies:
            alert_item: dict[str, Any] = {
                "PK": build_twin_pk(event.vehicle_id),
                "SK": f"ALERT#{alert.alert_code}",
                "entity_type": "VEHICLE_ALERT",
                "vehicle_id": event.vehicle_id,
                "operator_id": event.operator_id,
                "alert_code": alert.alert_code,
                "severity": alert.severity,
                "message": alert.message,
                "event_id": event.event_id,
                "event_ts": event_ts_iso,
                "ttl_epoch": ttl_epoch,
            }
            try:
                self._table.put_item(
                    Item=alert_item,
                    ConditionExpression="attribute_not_exists(event_ts) OR event_ts < :incoming_ts",
                    ExpressionAttributeValues={":incoming_ts": event_ts_iso},
                )
                alerts_written += 1
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise

        return {"updated": updated, "alerts_written": alerts_written}

    def get_vehicle_twin(self, vehicle_id: str) -> dict[str, Any] | None:
        """Fetch live twin and any active alerts for a vehicle in a single Partition Query."""
        resp = self._table.query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": build_twin_pk(vehicle_id)},
        )
        items = resp.get("Items", [])
        if not items:
            return None

        twin: dict[str, Any] | None = None
        alerts: list[dict[str, Any]] = []
        for item in items:
            if item.get("SK") == "TWIN#LATEST":
                twin = _decimal_to_native(item)
            elif str(item.get("SK", "")).startswith("ALERT#"):
                alerts.append(_decimal_to_native(item))

        if twin is None:
            return None
        twin["alerts"] = _unexpired(alerts)
        return twin

    def list_operator_vehicles(self, operator_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """List live vehicle twins for an operator via GSI1."""
        resp = self._table.query(
            IndexName="GSI1",
            KeyConditionExpression="GSI1PK = :gsi1pk",
            ExpressionAttributeValues={":gsi1pk": build_operator_gsi_pk(operator_id)},
            Limit=limit,
        )
        return [_decimal_to_native(item) for item in resp.get("Items", [])]


def _unexpired(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop alerts past their TTL (DynamoDB TTL deletion is asynchronous, up to ~48h late)."""
    now_epoch = int(datetime.now(UTC).timestamp())
    return [a for a in alerts if int(a.get("ttl_epoch", now_epoch + 1)) > now_epoch]


def _decimal_to_native(obj: Any) -> Any:
    """Convert DynamoDB ``Decimal`` values back to ``int`` or ``float``, recursively.

    Args:
        obj: Value, list or dict read from DynamoDB.

    Returns:
        The same structure with whole numbers as ``int`` and the rest as ``float``.
    """
    if isinstance(obj, list):
        return [_decimal_to_native(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _decimal_to_native(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj
