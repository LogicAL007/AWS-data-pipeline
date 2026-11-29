from __future__ import annotations

import argparse
import logging
from collections.abc import Iterator
from pathlib import Path

from fleet_telemetry.bridge.sinks import HttpApiGatewaySink, KinesisDirectSink, TelemetrySink
from fleet_telemetry.bridge.sources import (
    stream_fixture_file,
    stream_hsl_mqtt,
    stream_simulated_helsinki_fleet,
)
from fleet_telemetry.config import configure_logging, get_settings
from fleet_telemetry.contracts.events import TelemetryEventV1

logger = logging.getLogger(__name__)


def run_bridge(
    events: Iterator[TelemetryEventV1],
    sink: TelemetrySink,
    batch_size: int = 50,
) -> dict[str, int]:
    """Batch events from any source and deliver them to the configured sink."""
    buffer: list[TelemetryEventV1] = []
    totals = {"accepted": 0, "failed": 0, "batches": 0}

    for event in events:
        buffer.append(event)
        if len(buffer) >= batch_size:
            res = sink.send_batch(buffer)
            totals["accepted"] += res["accepted"]
            totals["failed"] += res["failed"]
            totals["batches"] += 1
            buffer.clear()

    if buffer:
        res = sink.send_batch(buffer)
        totals["accepted"] += res["accepted"]
        totals["failed"] += res["failed"]
        totals["batches"] += 1

    return totals


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the ``fleet-bridge`` command-line parser.

    Returns:
        Parser for the source, sink, event-count and duration options.
    """
    parser = argparse.ArgumentParser(
        prog="fleet-bridge",
        description="Stream live Helsinki HSL MQTT telemetry (or fixtures/simulation) into the AWS/Lakehouse pipeline.",
    )
    parser.add_argument(
        "--source",
        choices=["hsl-live", "fixture", "simulator"],
        default="hsl-live",
        help="Event source mode.",
    )
    parser.add_argument(
        "--sink",
        choices=["api", "kinesis", "local-lakehouse"],
        default="local-lakehouse",
        help="Target sink (`local-lakehouse` runs end-to-end locally with zero Docker/AWS).",
    )
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--max-events", type=int, default=300)
    parser.add_argument("--duration-sec", type=float, default=None)
    parser.add_argument(
        "--fixture-path",
        type=Path,
        default=Path("tests/fixtures/hsl_sample_events.jsonl"),
    )
    parser.add_argument("--topic", type=str, default=None, help="Override HSL MQTT topic filter.")
    parser.add_argument(
        "--clickhouse",
        choices=["auto", "on", "off"],
        default="auto",
        help="local-lakehouse sink only: also load ClickHouse (`auto` = when reachable).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Stream telemetry from the chosen source into the chosen sink.

    Args:
        argv: Command-line arguments; ``None`` reads ``sys.argv``.

    Returns:
        Process exit code: 0 when every event was accepted.
    """
    args = build_arg_parser().parse_args(argv)
    settings = get_settings()
    configure_logging(settings)

    if args.source == "hsl-live":
        source_iter = stream_hsl_mqtt(
            host=settings.hsl_mqtt_host,
            port=settings.hsl_mqtt_port,
            topic=args.topic or settings.hsl_mqtt_topic,
            max_events=args.max_events,
            duration_sec=args.duration_sec,
        )
    elif args.source == "fixture":
        source_iter = stream_fixture_file(args.fixture_path, refresh_timestamps=True)
    else:
        source_iter = stream_simulated_helsinki_fleet(total_events=args.max_events)

    sink: TelemetrySink
    if args.sink == "api":
        sink = HttpApiGatewaySink(api_base_url=settings.ingest_api_url)
    elif args.sink == "kinesis":
        sink = KinesisDirectSink(
            stream_name=settings.kinesis_stream_name,
            kinesis_client=settings.aws_client("kinesis"),
        )
    else:
        from fleet_telemetry.lakehouse.local_pipeline import (
            ClickHouseAnalyticalLoader,
            LocalEndToEndSink,
            try_build_clickhouse_loader,
        )

        ch_loader: ClickHouseAnalyticalLoader | None = None
        if args.clickhouse == "on":
            ch_loader = ClickHouseAnalyticalLoader.from_settings(settings)
        elif args.clickhouse == "auto":
            ch_loader = try_build_clickhouse_loader(settings)
        logger.info("Local lakehouse sink (ClickHouse loading: %s)", "on" if ch_loader else "off")
        sink = LocalEndToEndSink(lakehouse_dir=settings.local_lakehouse_dir, clickhouse_loader=ch_loader)

    try:
        totals = run_bridge(source_iter, sink, batch_size=args.batch_size)
        logger.info("Bridge finished: %s", totals)
        return 0 if totals["failed"] == 0 else 1
    finally:
        sink.close()


if __name__ == "__main__":
    raise SystemExit(main())
