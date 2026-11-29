"""Operational Replay & DLQ Redrive CLI (`fleet-replay`).

Enables safe, idempotent recovery:
  1. `bronze-replay`: Replays a date partition (`dt=YYYY-MM-DD`) from immutable Bronze
     back through Silver curation or Kinesis (safe because `event_id` deduplication
     and DynamoDB monotonic timestamp guards prevent duplicates or state regressions).
  2. `dlq-inspect`: Peeks poison pills in the SQS Dead-Letter Queue with failure counts.
"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

from fleet_telemetry.bridge.sinks import KinesisDirectSink
from fleet_telemetry.config import configure_logging, get_settings
from fleet_telemetry.lakehouse.silver_curation import (
    LocalLakehouseStore,
    curate_events,
    read_local_bronze,
)

logger = logging.getLogger(__name__)


def replay_local_bronze_partition(
    lakehouse_dir: Path,
    dt: str,
    target: str = "silver",
) -> dict[str, int]:
    """Replay all immutable Bronze files for `dt=YYYY-MM-DD`."""
    part_dir = lakehouse_dir / "bronze" / "hsl_hfp" / f"dt={dt}"
    if not part_dir.exists():
        logger.warning("No Bronze partition found at %s", part_dir)
        return {"loaded": 0, "replayed": 0}

    parsed = read_local_bronze(sorted(part_dir.rglob("*.jsonl.gz")))
    events = parsed.events
    if parsed.rejects:
        logger.warning("%d Bronze records fail the contract and are skipped", len(parsed.rejects))

    if target == "silver":
        report = curate_events(
            events,
            LocalLakehouseStore(lakehouse_dir),
            batch_id=f"replay-{dt}",
            rejects=parsed.rejects,
        )
        logger.info("Replayed %d Bronze events into Silver: %s", len(events), report)
        return {"loaded": len(events), "replayed": report.silver_valid}

    settings = get_settings()
    sink = KinesisDirectSink(
        stream_name=settings.kinesis_stream_name,
        kinesis_client=settings.aws_client("kinesis"),
    )
    accepted = 0
    for idx in range(0, len(events), 200):
        res = sink.send_batch(events[idx : idx + 200])
        accepted += res["accepted"]
    return {"loaded": len(events), "replayed": accepted}


def inspect_sqs_dlq(queue_url: str, max_messages: int = 10) -> list[dict[str, object]]:
    """Non-destructively peek messages in the SQS DLQ (VisibilityTimeout=5s)."""
    settings = get_settings()
    sqs = settings.aws_client("sqs")
    resp = sqs.receive_message(
        QueueUrl=queue_url,
        MaxNumberOfMessages=min(10, max_messages),
        VisibilityTimeout=5,
    )
    results: list[dict[str, object]] = []
    for msg in resp.get("Messages", []):
        try:
            body = json.loads(msg["Body"])
        except json.JSONDecodeError:
            body = {"raw": msg["Body"]}
        results.append({"message_id": msg["MessageId"], "body": body})
    return results


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = argparse.ArgumentParser(prog="fleet-replay", description="Bronze replay and DLQ triage CLI.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_replay = sub.add_parser("bronze-replay", help="Replay a Bronze dt=YYYY-MM-DD partition.")
    p_replay.add_argument("--dt", required=True, help="Date partition in YYYY-MM-DD format.")
    p_replay.add_argument("--target", choices=["silver", "kinesis"], default="silver")

    p_dlq = sub.add_parser("dlq-inspect", help="Inspect poison pills in SQS DLQ.")
    p_dlq.add_argument("--queue-url", default=None)

    args = parser.parse_args(argv)
    settings = get_settings()

    if args.command == "bronze-replay":
        res = replay_local_bronze_partition(settings.local_lakehouse_dir, dt=args.dt, target=args.target)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "dlq-inspect":
        url = args.queue_url or settings.sqs_dlq_url
        if not url:
            logger.error("SQS_DLQ_URL is not configured.")
            return 1
        msgs = inspect_sqs_dlq(url)
        print(json.dumps(msgs, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
