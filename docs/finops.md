# FinOps Cost Model & Architecture Trade-Offs (AWS `eu-west-1`)

A Staff Data Engineer designs for **predictable unit economics** as telemetry scales from dev demos to city-wide 1 Hz fleets.

## Monthly Cost Estimate Across 3 Scales

Assumptions: average compressed telemetry event ~350 bytes raw JSON (~90 bytes Parquet/ZSTD), 14-day hot EBS window in ClickHouse with automatic TTL tiering to S3 cold storage, and **S3/DynamoDB VPC Gateway Endpoints** (eliminating NAT Gateway data processing charges).

| Component | Dev / Demo (100K events/day) | City Fleet (10M events/day, ~115/s) | Metro Scale (100M events/day, ~1,150/s) |
| :--- | :---: | :---: | :---: |
| **API Gateway HTTP API** (\$1.00/M reqs, batched 50/req) | \$0.10 | \$6.00 | \$60.00 |
| **Kinesis Data Streams** (On-Demand vs Provisioned*) | \$30.00 | \$52.00 | \$240.00 |
| **Kinesis Data Firehose** (\$0.029/GB ingested) | \$0.10 | \$3.10 | \$31.00 |
| **AWS Lambda** (ARM64 Graviton2, batched 100/invoke) | \$0.20 | \$4.50 | \$45.00 |
| **DynamoDB** (Single-Table On-Demand, ~200 vehicles → 5,000) | \$1.50 | \$28.00 | \$190.00 |
| **S3 Lakehouse** (Bronze GZIP + Silver Parquet + ClickHouse Cold) | \$0.50 | \$12.00 | \$95.00 |
| **Self-Hosted ClickHouse on AWS EC2** (Graviton3 `m7g` + GP3 EBS) | \$0.00 *(shared host, `fleet_analytics_dev` schema)* | \$118.00 (`m7g.xlarge` + 250GB GP3) | \$265.00 (`m7g.2xlarge` + 500GB GP3) |
| **Ops host: Airflow 3 + Grafana** (Graviton `t4g` + 50 GB GP3) | \$53.00 (`t4g.large`) | \$53.00 (`t4g.large`) | \$102.00 (`t4g.xlarge`) |
| **Networking (NAT + Free S3/DDB Gateway Endpoints)** | \$34.00 | \$38.00 | \$45.00 |
| **Estimated Monthly Total** | **~\$119 / mo** | **~\$315 / mo** | **~\$1,073 / mo** |

*\*Breakeven Note*: Kinesis **On-Demand** is ideal below ~3 MB/s sustained traffic to avoid shard management; above ~40M events/day sustained steady load, switching `stream_mode` to **Provisioned** cuts Kinesis spend by ~40%.

## Why Self-Hosted ClickHouse + S3 Tiering Beats Managed Redshift Here

| Analytical Engine | 10M events/day (~300M rows/mo) Est. Cost | Query p95 (1m Rollup / Anomaly Scan) | Operational Trade-Off |
| :--- | :---: | :---: | :--- |
| **Self-Hosted ClickHouse (Graviton3 EC2 + S3 Cold Tier)** | **~\$130 / mo** (EC2 + EBS + S3) | **15 – 80 ms** (Materialized Views) | Requires patching/backups via Terraform + SSM, **5–8x cheaper** for continuous 24/7 real-time IoT ingestion. |
| **Amazon Redshift Serverless** (min 32 RPU active continuously) | ~\$850 – \$1,800 / mo | 400 ms – 2.5 s | Zero server maintenance, but continuous 1 Hz streaming keeps RPUs awake 24/7, exploding cost. |
| **Amazon Athena + Iceberg only** | ~\$30 – \$80 / mo | 2 – 8 s (cold scan latency) | Cheapest for ad-hoc BI, too slow for auto-refreshing real-time NOC dashboards. |

## Key FinOps Optimizations Built Into Terraform
1. **S3 & DynamoDB Gateway VPC Endpoints** (`infra/terraform/modules/network/main.tf`): ClickHouse reading Silver Parquet and tiering cold partitions to S3 traverses AWS's private backbone at **\$0.00/GB** instead of paying \$0.045/GB through NAT Gateway.
2. **ARM64 Graviton Compute Everywhere**: Both AWS Lambdas (`architectures = ["arm64"]`) and ClickHouse EC2 (`m7g.*`) deliver ~20% better price-performance than x86_64.
3. **S3 Lifecycle Tiering**: Immutable Bronze GZIP files transition to `GLACIER_IR` after 90 days (cutting cold storage costs by ~80% while remaining instantly readable for emergency backfills).
4. **Managed Firehose for Bronze landing**: no Lambda runs per Kinesis micro-batch just to write files. The curator Lambda runs once per Firehose object (up to 64 MB / 60 s buffers), so it costs almost nothing.
5. **Pull-based ClickHouse ingestion**: ClickHouse reads Silver Parquet straight from S3 through the free S3 Gateway Endpoint. There are no loader instances, no VPC-attached Lambdas, and no NAT data charges.
6. **Self-hosted orchestration**: Airflow + Grafana share one Graviton host (~\$53/mo) instead of Amazon MWAA plus Amazon Managed Grafana.
7. **Schema-per-environment ClickHouse isolation**: `dev` uses `fleet_analytics_dev` on the shared ClickHouse EC2 instance (`create_clickhouse_instance = false`) instead of running a redundant dev EC2 + EBS volume (saving ~\$58/mo).
