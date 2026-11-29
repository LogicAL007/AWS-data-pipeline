# Design Doc: Connected Fleet Telemetry Platform

**Status:** implemented locally (Docker + LocalStack); AWS path validated with `terraform validate` only, not yet run under load.
**Scale baseline (1x):** 10M events/day (~115 events/s average, ~350/s peak), the "City Fleet" tier in [finops.md](../finops.md).

## 1. Problem and requirements
Ingest 1 Hz vehicle telemetry (Helsinki HSL MQTT or a simulator) and serve two audiences: operators who
need each vehicle's **live state** in seconds, and analysts who need **trustworthy daily KPIs/OKRs**
(on-time performance, safety, maintenance risk) within the hour.

| Requirement | How it is met |
| :--- | :--- |
| Live vehicle state (point lookups) | Kinesis → twin consumer Lambda → DynamoDB single-table twin; monotonic updates ignore late replays |
| Analytics with late / offline data | S3 Bronze (raw, replayable) → Silver Parquet + Quarantine → ClickHouse; dbt incremental models re-merge a 2-day lookback window |
| No silent data loss | Contract validation, quarantine with reasons, per-object reconciliation (Bronze = Silver + Quarantine + rejects + duplicates), DLQs |
| Count every event exactly once in analytics | Per-file exactly-once load (`lakehouse_ingest_log`) **plus** per-event dedup on write (sort-key anti-join) |
| Reproducible, keyless infrastructure | Terraform modules, dev/prod roots, GitHub OIDC roles (read-only plan, environment-gated apply) |

## 2. Performance targets (SLOs)
Targets, **not yet measured in AWS**; the next milestone is a sustained load test that reports these.

| SLO | Target |
| :--- | :--- |
| Live twin freshness (event → DynamoDB) | p95 ≤ 5 s |
| Raw analytics freshness (event → `raw_telemetry_events`) | p95 ≤ 20 min in AWS (Firehose buffer + 15-min load), ≤ 7 min locally |
| Mart freshness (event → KPI tables) | p95 ≤ 35 min (raw + 15-min transform cadence) |
| Dashboard queries on materialized-view rollups | p95 < 1 s |
| Duplicates in `raw_telemetry_events` | 0 (dbt test on the recent window; severity `warn`) |
| Unit cost | ≤ \$1.10 per million events at 1x, ≤ \$0.40 at 10x ([finops.md](../finops.md)) |
| Recovery | RPO 0 for accepted events (Bronze in S3 is the source of truth); analytics rebuilt by replaying Bronze → Silver |

## 3. Key decisions and rejected alternatives

| Decision | Chosen | Rejected, and why |
| :--- | :--- | :--- |
| Analytical store | Self-hosted ClickHouse on Graviton EC2, S3 cold tier | Redshift Serverless: 24/7 streaming keeps RPUs awake (5–8x cost). Athena + Iceberg only: 2–8 s scans, too slow for live dashboards |
| Warehouse load | ClickHouse pulls Silver Parquet from S3 (`s3()`) | Lambda/connector push: needs VPC-attached compute, NAT cost, and couples streaming to warehouse uptime |
| Deduplication | **On write**: latest version per `event_id` in the batch, then an anti-join on the full sort key `(operator_id, transport_mode, vehicle_id, event_ts, event_id)` | `FINAL` / query-time dedup: cost grows with the table on every read, and materialized views still count every duplicate insert (measured locally: rollups were 2.56x inflated) |
| Transform cadence | 15-minute cron that skips when no files were loaded since the last success | Asset-triggered per load: dbt's fixed per-run cost multiplied by load frequency, with no batching |
| Model maintenance | Incremental everywhere history grows (`insert_overwrite` by day for facts/KPIs, `delete+insert` by surrogate key for dimensions) | Full rebuilds: cost proportional to history; fine at demo size, linear growth forever |
| Modelling | Kimball star (conformed dims, additive periodic-snapshot facts) feeding KPI and OKR marts | One wide mart per dashboard: duplicated business logic, ratios that cannot be re-aggregated |
| Orchestration | Airflow 3 + Cosmos on one Graviton host | MWAA: several times the host cost for two DAGs. Streaming engines (Flink/Spark): ops overhead not justified when ClickHouse MVs cover real-time aggregates |

## 4. What changes at 10x and 100x

| Component | 1x (10M/day) | 10x (100M/day, ~1,150/s) | 100x (1B/day, ~11,500/s avg, ~35k/s peak) |
| :--- | :--- | :--- | :--- |
| Kinesis | On-demand | Switch to provisioned (~40% cheaper above ~40M/day) | Provisioned, ~35+ shards; partition key stays `vehicle_id` |
| Twin writes (DynamoDB) | 1 upsert per event | Same, on-demand | **Conflate**: write the latest state per vehicle per batch; otherwise ~11.5k writes/s dominates total cost |
| Silver files / staging | Glob listing of 2 dt partitions; `lakehouse_ingest_log` anti-join | Add a TTL to the ingest log and restrict the anti-join to the scanned dt prefixes | Replace listing with an S3 event → SQS manifest; compact small Parquet files hourly |
| Raw load dedup | Sort-key anti-join, cost ∝ batch | Unchanged | Unchanged (index range reads); load every 1–5 min to keep batches small |
| dbt incremental window | 2-day lookback every 15 min | Fine | Split freshness from late data: refresh *today* every 15 min, re-merge the 2-day window hourly. Move vehicle × day aggregation into insert-time `AggregatingMergeTree` MVs so dbt reads pre-aggregated rows |
| ClickHouse | 1 node, 14 days hot on EBS | Bigger instance + EBS (finops: `m7g.2xlarge`, 500 GB) | 2 replicas with ClickHouse Keeper for availability; shard by `operator_id` if query concurrency demands; hot window sized to ~30–50 GB/day compressed |
| Airflow | 1 `t4g.large` host | `t4g.xlarge` | Unchanged for orchestration; dbt only sends SQL. Split dev/prod into separate AWS accounts |

## 5. Risks and open questions
- **Unmeasured performance.** All SLOs above are targets; a load test with the simulator (N vehicles × 1 Hz for 1 h) must report per-stage p95 latency and cost per million events.
- **Late data beyond the lookback.** Events older than `incremental_lookback_days` reach the raw table but not the marts until a full refresh; the window is a cost/correctness dial.
- **Every writer must dedupe.** Both writers (the S3 pull load and the direct push loader used by the zero-Docker mode and CI) dedupe on write; any new writer must too, because staging no longer reads with `FINAL`. `ReplacingMergeTree` remains a safety net, and a dbt `unique` test on the recent window catches a writer that forgets.
- **Least privilege.** Apply roles use `AdministratorAccess`; scope them per module before production.
