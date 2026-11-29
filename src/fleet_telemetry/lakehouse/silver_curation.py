from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.parquet as pq
from pydantic import ValidationError

from fleet_telemetry.config import configure_logging, get_settings
from fleet_telemetry.contracts.events import TelemetryEventV1
from fleet_telemetry.contracts.validator import validate_silver_quality

logger = logging.getLogger(__name__)

BRONZE_PREFIX = "bronze/hsl_hfp"
SILVER_PREFIX = "silver/telemetry"
QUARANTINE_PREFIX = "quarantine/telemetry"
CONTRACT_ERRORS_PREFIX = "quarantine/contract_errors"

_TS = pa.timestamp("ms", tz="UTC")

SILVER_SCHEMA = pa.schema(
    [
        pa.field("event_id", pa.string(), nullable=False),
        pa.field("schema_version", pa.string(), nullable=False),
        pa.field("event_type", pa.string(), nullable=False),
        pa.field("transport_mode", pa.string(), nullable=False),
        pa.field("operator_id", pa.string(), nullable=False),
        pa.field("vehicle_id", pa.string(), nullable=False),
        pa.field("route_id", pa.string(), nullable=False),
        pa.field("route_short_name", pa.string(), nullable=False),
        pa.field("direction_id", pa.string(), nullable=False),
        pa.field("headsign", pa.string(), nullable=False),
        pa.field("event_ts", _TS, nullable=False),
        pa.field("ingested_ts", _TS, nullable=False),
        pa.field("latitude", pa.float64()),
        pa.field("longitude", pa.float64()),
        pa.field("speed_mps", pa.float32()),
        pa.field("speed_kph", pa.float32()),
        pa.field("acceleration_mps2", pa.float32()),
        pa.field("heading_deg", pa.int16()),
        pa.field("odometer_m", pa.int64()),
        pa.field("delay_sec", pa.int32()),
        pa.field("door_open", pa.bool_()),
        pa.field("location_source", pa.string(), nullable=False),
        pa.field("occupancy_level", pa.int16()),
        pa.field("is_offline_replay", pa.bool_(), nullable=False),
        pa.field("event_lag_sec", pa.float64(), nullable=False),
        pa.field("anomaly_codes", pa.list_(pa.string()), nullable=False),
        pa.field("has_critical_anomaly", pa.bool_(), nullable=False),
    ]
)

QUARANTINE_SCHEMA = pa.schema(
    [
        *SILVER_SCHEMA,
        pa.field("quarantine_reasons", pa.list_(pa.string()), nullable=False),
        pa.field("raw_payload", pa.string(), nullable=False),
    ]
)


@dataclass(frozen=True)
class CurationReport:
    """Reconciliation metrics proving zero silent data loss between Bronze and Silver."""

    bronze_total: int
    duplicates_removed: int
    silver_valid: int
    quarantined: int
    silver_files: tuple[str, ...]
    quarantine_files: tuple[str, ...]
    contract_rejected: int = 0
    contract_error_files: tuple[str, ...] = ()

    @property
    def reconciled(self) -> bool:
        """Check that every Bronze record is accounted for.

        Returns:
            ``True`` if Bronze total minus rejects and duplicates equals Silver plus Quarantine.
        """
        return (self.bronze_total - self.contract_rejected - self.duplicates_removed) == (
            self.silver_valid + self.quarantined
        )


@dataclass(frozen=True)
class ContractReject:
    """A Bronze record that could not be parsed into `TelemetryEventV1`."""

    raw: str
    error: str


@dataclass
class ParsedBronze:
    """Result of decoding one Bronze payload."""

    events: list[TelemetryEventV1] = field(default_factory=list)
    rejects: list[ContractReject] = field(default_factory=list)

    @property
    def total(self) -> int:
        """Count every record read from the Bronze payload.

        Returns:
            Parsed events plus rejected lines.
        """
        return len(self.events) + len(self.rejects)


class LakehouseStore(Protocol):
    """Minimal object-store interface shared by the local filesystem and S3 backends."""

    def put_bytes(self, key: str, data: bytes) -> str:
        """Persist `data` under `key` and return a human-readable URI."""
        ...


class LocalLakehouseStore:
    """Filesystem-backed lakehouse rooted at `lakehouse_dir`."""

    def __init__(self, lakehouse_dir: Path) -> None:
        """Create a store that writes lakehouse objects under a local folder.

        Args:
            lakehouse_dir: Root folder; object keys become relative paths below it.
        """
        self._root = lakehouse_dir

    def put_bytes(self, key: str, data: bytes) -> str:
        """Write an object to the local lakehouse, creating parent folders.

        Args:
            key: Object key, used as a relative path.
            data: Object content.

        Returns:
            The path of the written file.
        """
        path = self._root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)


class S3LakehouseStore:
    """S3 (or LocalStack S3) backed lakehouse bucket."""

    def __init__(self, bucket: str, s3_client: Any) -> None:
        """Create a store that writes lakehouse objects to an S3 bucket.

        Args:
            bucket: Lakehouse bucket name.
            s3_client: boto3 S3 client.
        """
        self._bucket = bucket
        self._s3 = s3_client

    def put_bytes(self, key: str, data: bytes) -> str:
        """Upload an object to the lakehouse bucket.

        Args:
            key: Object key.
            data: Object content.

        Returns:
            The ``s3://`` URI of the object.
        """
        self._s3.put_object(Bucket=self._bucket, Key=key, Body=data)
        return f"s3://{self._bucket}/{key}"



def _iter_json_documents(text: str) -> Iterable[str]:
    """Yield JSON documents from NDJSON *or* back-to-back concatenated JSON.

    Firehose is configured to append a newline per record, but this keeps the curator correct
    for objects written before that setting (or by producers that omit delimiters).
    """
    decoder = json.JSONDecoder()
    idx = 0
    length = len(text)
    while idx < length:
        while idx < length and text[idx] in " \t\r\n":
            idx += 1
        if idx >= length:
            break
        try:
            _, end = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            newline = text.find("\n", idx)
            end = length if newline == -1 else newline
        yield text[idx:end]
        idx = end


def parse_bronze_payload(raw: bytes) -> ParsedBronze:
    """Decode a (possibly GZIP-compressed) Bronze object into events plus contract rejects."""
    data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    text = data.decode("utf-8", errors="replace")
    parsed = ParsedBronze()
    for doc in _iter_json_documents(text):
        try:
            parsed.events.append(TelemetryEventV1.model_validate_json(doc))
        except ValidationError as exc:
            parsed.rejects.append(ContractReject(raw=doc, error=str(exc.errors()[:3])))
    return parsed



def _event_to_silver_row(event: TelemetryEventV1) -> dict[str, Any]:
    """Flatten an event into a Silver Parquet row, with its anomaly codes.

    Args:
        event: Validated telemetry event.

    Returns:
        Row matching the Silver Parquet schema (empty strings instead of missing route fields).
    """
    anomalies = event.detect_anomalies()
    return {
        "event_id": event.event_id,
        "schema_version": event.schema_version,
        "event_type": event.event_type,
        "transport_mode": event.transport_mode.value,
        "operator_id": event.operator_id,
        "vehicle_id": event.vehicle_id,
        "route_id": event.route_id or "",
        "route_short_name": event.route_short_name or "",
        "direction_id": event.direction_id or "",
        "headsign": event.headsign or "",
        "event_ts": event.event_ts.astimezone(UTC),
        "ingested_ts": event.ingested_ts.astimezone(UTC),
        "latitude": event.latitude,
        "longitude": event.longitude,
        "speed_mps": event.speed_mps,
        "speed_kph": event.speed_kph,
        "acceleration_mps2": event.acceleration_mps2,
        "heading_deg": event.heading_deg,
        "odometer_m": event.odometer_m,
        "delay_sec": event.delay_sec,
        "door_open": event.door_open,
        "location_source": event.location_source or "UNKNOWN",
        "occupancy_level": event.occupancy_level,
        "is_offline_replay": event.is_offline_replay,
        "event_lag_sec": event.event_lag_sec,
        "anomaly_codes": [a.alert_code for a in anomalies],
        "has_critical_anomaly": any(a.severity == "CRITICAL" for a in anomalies),
    }


def _parquet_bytes(rows: list[dict[str, Any]], schema: pa.Schema) -> bytes:
    """Serialise rows to zstd-compressed Parquet.

    Args:
        rows: Rows to write.
        schema: Arrow schema of the file.

    Returns:
        The Parquet file content.
    """
    buf = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), buf, compression="zstd")
    return buf.getvalue()


def _default_suffix() -> str:
    """Build a unique, sortable file suffix from the current UTC time.

    Returns:
        Timestamp such as ``20260606T120000123456Z``.
    """
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def curate_events(
    events: Iterable[TelemetryEventV1],
    store: LakehouseStore,
    batch_id: str | None = None,
    reference_now: datetime | None = None,
    rejects: Sequence[ContractReject] = (),
) -> CurationReport:
    """Deduplicate by `event_id`, split valid vs quarantine, and write partitioned Parquet.

    `batch_id` names the output files. Passing a deterministic id (e.g. derived from the Bronze
    object key) makes re-runs overwrite the same files instead of creating duplicates.
    """
    bronze_total = len(rejects)
    seen_ids: set[str] = set()
    duplicates = 0

    silver_by_dt: dict[str, list[dict[str, Any]]] = {}
    quarantine_by_dt: dict[str, list[dict[str, Any]]] = {}

    for event in events:
        bronze_total += 1
        if event.event_id in seen_ids:
            duplicates += 1
            continue
        seen_ids.add(event.event_id)

        dt_str = event.event_ts.astimezone(UTC).strftime("%Y-%m-%d")
        qr = validate_silver_quality(event, reference_now=reference_now)
        row = _event_to_silver_row(event)

        if qr.is_valid:
            silver_by_dt.setdefault(dt_str, []).append(row)
        else:
            row["quarantine_reasons"] = list(qr.reasons)
            row["raw_payload"] = event.to_kinesis_payload()
            quarantine_by_dt.setdefault(dt_str, []).append(row)

    suffix = batch_id or _default_suffix()
    silver_files = [
        store.put_bytes(f"{SILVER_PREFIX}/dt={dt}/part-{suffix}.parquet", _parquet_bytes(rows, SILVER_SCHEMA))
        for dt, rows in silver_by_dt.items()
    ]
    quarantine_files = [
        store.put_bytes(
            f"{QUARANTINE_PREFIX}/dt={dt}/quarantine-{suffix}.parquet",
            _parquet_bytes(rows, QUARANTINE_SCHEMA),
        )
        for dt, rows in quarantine_by_dt.items()
    ]

    contract_error_files: list[str] = []
    if rejects:
        dt_str = datetime.now(UTC).strftime("%Y-%m-%d")
        lines = "\n".join(json.dumps({"error": r.error, "raw": r.raw}) for r in rejects) + "\n"
        contract_error_files.append(
            store.put_bytes(
                f"{CONTRACT_ERRORS_PREFIX}/dt={dt_str}/rejects-{suffix}.jsonl.gz",
                gzip.compress(lines.encode("utf-8")),
            )
        )

    report = CurationReport(
        bronze_total=bronze_total,
        duplicates_removed=duplicates,
        silver_valid=sum(len(v) for v in silver_by_dt.values()),
        quarantined=sum(len(v) for v in quarantine_by_dt.values()),
        silver_files=tuple(silver_files),
        quarantine_files=tuple(quarantine_files),
        contract_rejected=len(rejects),
        contract_error_files=tuple(contract_error_files),
    )
    if not report.reconciled:
        raise RuntimeError(f"Bronze-to-Silver reconciliation mismatch: {report}")
    return report


def curate_events_to_parquet(
    events: Iterable[TelemetryEventV1],
    lakehouse_dir: Path,
    batch_id: str | None = None,
    reference_now: datetime | None = None,
) -> CurationReport:
    """Curate events into a local filesystem lakehouse."""
    return curate_events(
        events,
        LocalLakehouseStore(lakehouse_dir),
        batch_id=batch_id,
        reference_now=reference_now,
    )


def bronze_batch_id(bronze_key: str) -> str:
    """Deterministic output-file id for a Bronze object (idempotent re-curation)."""
    return hashlib.sha256(bronze_key.encode("utf-8")).hexdigest()[:20]


def curate_s3_bronze_object(
    s3_client: Any,
    bucket: str,
    key: str,
    reference_now: datetime | None = None,
) -> CurationReport:
    """Curate one Bronze object (as delivered by Firehose) into S3 Silver + Quarantine."""
    body = s3_client.get_object(Bucket=bucket, Key=key)["Body"].read()
    parsed = parse_bronze_payload(body)
    return curate_events(
        parsed.events,
        S3LakehouseStore(bucket, s3_client),
        batch_id=bronze_batch_id(key),
        reference_now=reference_now,
        rejects=parsed.rejects,
    )



def write_bronze_batch_local(
    events: Sequence[TelemetryEventV1],
    lakehouse_dir: Path,
    batch_id: str | None = None,
) -> list[Path]:
    """Write immutable GZIP NDJSON Bronze files partitioned by `dt=YYYY-MM-DD/hr=HH`."""
    grouped: dict[tuple[str, str], list[str]] = {}
    for event in events:
        dt_str = event.event_ts.astimezone(UTC).strftime("%Y-%m-%d")
        hr_str = event.event_ts.astimezone(UTC).strftime("%H")
        grouped.setdefault((dt_str, hr_str), []).append(event.to_kinesis_payload())

    written: list[Path] = []
    suffix = batch_id or _default_suffix()
    for (dt_str, hr_str), lines in grouped.items():
        part_dir = lakehouse_dir / BRONZE_PREFIX / f"dt={dt_str}" / f"hr={hr_str}"
        part_dir.mkdir(parents=True, exist_ok=True)
        out_path = part_dir / f"batch-{suffix}.jsonl.gz"
        with gzip.open(out_path, "wt", encoding="utf-8") as gz:
            gz.write("\n".join(lines) + "\n")
        written.append(out_path)
    return written


def read_local_bronze(paths: Iterable[Path]) -> ParsedBronze:
    """Decode local Bronze GZIP NDJSON files."""
    merged = ParsedBronze()
    for path in paths:
        parsed = parse_bronze_payload(path.read_bytes())
        merged.events.extend(parsed.events)
        merged.rejects.extend(parsed.rejects)
    return merged


def curate_bronze_directory(lakehouse_dir: Path, batch_id: str | None = None) -> CurationReport:
    """Scan all local Bronze GZIP NDJSON files and produce Silver + Quarantine."""
    bronze_root = lakehouse_dir / BRONZE_PREFIX
    if not bronze_root.exists():
        return CurationReport(0, 0, 0, 0, (), ())
    parsed = read_local_bronze(sorted(bronze_root.rglob("*.jsonl.gz")))
    return curate_events(
        parsed.events,
        LocalLakehouseStore(lakehouse_dir),
        batch_id=batch_id,
        rejects=parsed.rejects,
    )


def list_s3_bronze_keys(s3_client: Any, bucket: str, prefix: str) -> list[str]:
    """List Bronze object keys under `prefix` (used for S3 backfills)."""
    keys: list[str] = []
    paginator = s3_client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        keys.extend(obj["Key"] for obj in page.get("Contents", []))
    return sorted(keys)


def upload_lakehouse_to_s3(local_dir: Path, bucket: str, s3: Any) -> int:
    """Sync local Bronze/Silver/Quarantine Parquet & GZIP files to S3 (or LocalStack S3)."""
    uploaded = 0
    for path in sorted(local_dir.rglob("*")):
        if path.is_file() and path.suffix in {".parquet", ".gz"}:
            key = path.relative_to(local_dir).as_posix()
            s3.upload_file(str(path), bucket, key)
            uploaded += 1
    return uploaded


def main(argv: list[str] | None = None) -> int:
    """Curate Bronze telemetry into Silver Parquet and Quarantine (``fleet-curate``).

    Args:
        argv: Command-line arguments; ``None`` reads ``sys.argv``.

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(
        prog="fleet-curate",
        description="Curate Bronze telemetry into Silver Parquet + Quarantine (local dir or S3).",
    )
    parser.add_argument("--source", choices=["local", "s3"], default="local")
    parser.add_argument("--lakehouse-dir", type=Path, default=None, help="Local lakehouse root.")
    parser.add_argument(
        "--s3-prefix",
        default=f"{BRONZE_PREFIX}/",
        help="Bronze prefix to (re)curate with --source s3, e.g. bronze/hsl_hfp/dt=2026-06-06/",
    )
    parser.add_argument("--sync-s3", action="store_true", help="Upload local lakehouse files to S3.")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings)

    if args.source == "s3":
        s3 = settings.aws_client("s3")
        keys = list_s3_bronze_keys(s3, settings.s3_lakehouse_bucket, args.s3_prefix)
        totals = {"objects": 0, "silver_valid": 0, "quarantined": 0, "contract_rejected": 0}
        for key in keys:
            report = curate_s3_bronze_object(s3, settings.s3_lakehouse_bucket, key)
            totals["objects"] += 1
            totals["silver_valid"] += report.silver_valid
            totals["quarantined"] += report.quarantined
            totals["contract_rejected"] += report.contract_rejected
        logger.info("S3 curation complete: %s", totals)
        return 0

    lh_dir = args.lakehouse_dir or settings.local_lakehouse_dir
    report = curate_bronze_directory(lh_dir)
    logger.info("Curation complete: %s", report)

    if args.sync_s3:
        count = upload_lakehouse_to_s3(lh_dir, settings.s3_lakehouse_bucket, settings.aws_client("s3"))
        logger.info("Synced %d lakehouse objects to s3://%s", count, settings.s3_lakehouse_bucket)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
