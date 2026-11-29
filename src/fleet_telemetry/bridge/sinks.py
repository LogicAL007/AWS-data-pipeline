from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

import boto3
import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from fleet_telemetry.contracts.events import BatchTelemetryRequest, TelemetryEventV1

logger = logging.getLogger(__name__)

MAX_BATCH_EVENTS = 500


class TelemetrySink(ABC):
    """Abstract batch sink for the MQTT / replay bridge."""

    @abstractmethod
    def send_batch(self, events: Sequence[TelemetryEventV1]) -> dict[str, int]:
        """Deliver a batch of canonical telemetry events and return delivery counts."""

    def close(self) -> None:  # noqa: B027
        """Release underlying connections if any."""


class HttpApiGatewaySink(TelemetrySink):
    """Sends validated event batches to API Gateway POST /v1/telemetry/batch with backoff."""

    def __init__(self, api_base_url: str, api_key: str | None = None, timeout_sec: float = 10.0) -> None:
        """Create a sink that posts batches to the ingest API.

        Args:
            api_base_url: Base URL of the API Gateway (or the local emulator).
            api_key: Optional value for the ``x-api-key`` header.
            timeout_sec: Per-request timeout in seconds.
        """
        self._endpoint = f"{api_base_url.rstrip('/')}/v1/telemetry/batch"
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["x-api-key"] = api_key
        self._client = httpx.Client(headers=headers, timeout=timeout_sec)

    @retry(
        retry=retry_if_exception_type((httpx.TransportError, httpx.HTTPStatusError)),
        wait=wait_exponential_jitter(multiplier=0.5, max=10.0),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    def _post_with_retry(self, payload: str) -> httpx.Response:
        """Post one batch, retrying transport errors, 5xx and 429 with jittered backoff.

        Args:
            payload: JSON body of a ``BatchTelemetryRequest``.

        Returns:
            The final HTTP response.

        Raises:
            httpx.TransportError: If the connection still fails after the last attempt.
            httpx.HTTPStatusError: If the API still answers 5xx or 429 after the last attempt.
        """
        resp = self._client.post(self._endpoint, content=payload)
        if resp.status_code >= 500 or resp.status_code == 429:
            resp.raise_for_status()
        return resp

    def send_batch(self, events: Sequence[TelemetryEventV1]) -> dict[str, int]:
        """Send events to the batch endpoint in chunks of at most ``MAX_BATCH_EVENTS``.

        A 207 response means the ingest Lambda was partly throttled by Kinesis; its ``accepted`` and
        ``failed`` counts are used as reported.

        Args:
            events: Telemetry events to send.

        Returns:
            Counts of ``accepted`` and ``failed`` events.
        """
        if not events:
            return {"accepted": 0, "failed": 0}
        accepted = failed = 0
        for start in range(0, len(events), MAX_BATCH_EVENTS):
            chunk = list(events[start : start + MAX_BATCH_EVENTS])
            resp = self._post_with_retry(BatchTelemetryRequest(events=chunk).model_dump_json())
            if resp.status_code >= 400:
                logger.error("API Gateway rejected batch (%s): %s", resp.status_code, resp.text[:300])
                failed += len(chunk)
            elif resp.status_code == 207:
                body = resp.json()
                accepted += int(body.get("accepted", 0))
                failed += int(body.get("failed", len(chunk)))
            else:
                accepted += len(chunk)
        return {"accepted": accepted, "failed": failed}

    def close(self) -> None:
        """Close the HTTP connection pool."""
        self._client.close()


class KinesisDirectSink(TelemetrySink):
    """Writes batches directly to Kinesis Data Streams partitioned by `vehicle_id`."""

    def __init__(
        self,
        stream_name: str,
        region_name: str = "eu-west-1",
        endpoint_url: str | None = None,
        kinesis_client: Any | None = None,
        max_attempts: int = 4,
        base_backoff_sec: float = 0.1,
    ) -> None:
        """Create a sink that writes events straight to a Kinesis data stream.

        Args:
            stream_name: Kinesis stream name.
            region_name: AWS region of the stream.
            endpoint_url: Optional endpoint override, e.g. LocalStack.
            kinesis_client: Optional pre-built client; tests pass a fake.
            max_attempts: Attempts per chunk before remaining records count as failed.
            base_backoff_sec: First retry delay; it doubles on each attempt.
        """
        self._stream_name = stream_name
        self._max_attempts = max_attempts
        self._base_backoff_sec = base_backoff_sec
        self._client = kinesis_client or boto3.client(
            "kinesis",
            region_name=region_name,
            endpoint_url=endpoint_url,
        )

    def send_batch(self, events: Sequence[TelemetryEventV1]) -> dict[str, int]:
        """Write events to Kinesis in ``PutRecords`` chunks of at most ``MAX_BATCH_EVENTS``.

        Args:
            events: Telemetry events, partitioned by vehicle id.

        Returns:
            Counts of ``accepted`` and ``failed`` events.
        """
        accepted = failed = 0
        for start in range(0, len(events), MAX_BATCH_EVENTS):
            res = self._put_chunk(events[start : start + MAX_BATCH_EVENTS])
            accepted += res["accepted"]
            failed += res["failed"]
        return {"accepted": accepted, "failed": failed}

    def _put_chunk(self, events: Sequence[TelemetryEventV1]) -> dict[str, int]:
        """Put one chunk, retrying only the records Kinesis rejected, with exponential backoff.

        Args:
            events: At most ``MAX_BATCH_EVENTS`` events.

        Returns:
            Counts of ``accepted`` and ``failed`` events for the chunk.
        """
        pending: list[Any] = [
            {
                "Data": event.to_kinesis_payload().encode("utf-8"),
                "PartitionKey": event.vehicle_id,
            }
            for event in events
        ]

        accepted = 0
        for attempt in range(self._max_attempts):
            if not pending:
                break
            if attempt:
                time.sleep(self._base_backoff_sec * (2 ** (attempt - 1)))
            resp = self._client.put_records(StreamName=self._stream_name, Records=pending)
            failed_count = int(resp.get("FailedRecordCount", 0))
            accepted += len(pending) - failed_count
            if failed_count == 0:
                pending = []
                break
            pending = [
                record
                for record, result in zip(pending, resp["Records"], strict=True)
                if "ErrorCode" in result
            ]
            logger.warning(
                "Kinesis PutRecords partial throttle (%d failed) on attempt %d",
                len(pending),
                attempt + 1,
            )

        return {"accepted": accepted, "failed": len(pending)}
