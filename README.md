# AWS Connected Fleet IoT Telemetry & Self-Hosted ClickHouse Lakehouse Platform

[![CI](https://img.shields.io/badge/CI-ruff%20%7C%20mypy%20%7C%20pytest%20%7C%20dbt%20%7C%20terraform%20%7C%20e2e-blue)](.github/workflows/ci.yml)
[![CD](https://img.shields.io/badge/CD-Terraform%20dev%20%E2%86%92%20prod%20(OIDC)-7B42BC)](.github/workflows/cd.yml)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](pyproject.toml)
[![ClickHouse](https://img.shields.io/badge/OLAP-ClickHouse%20%2B%20S3%20Tiering-FFCC01.svg)](clickhouse/init/01_schema.sql)
[![Airflow 3](https://img.shields.io/badge/orchestration-Airflow%203%20%2B%20Cosmos-017CEE.svg)](airflow/dags)
[![Grafana](https://img.shields.io/badge/dashboards-Grafana%20(4%20provisioned)-F46800.svg)](grafana/dashboards)

A production-grade **streaming and analytical lakehouse platform** ingesting **live 1 Hz public transit fleet telemetry** from Helsinki Region Transport's open MQTT broker (`mqtt.hsl.fi:8883` — live buses, trams, metros, commuter trains, and ferries, **zero API key required**).

One Kinesis stream feeds **two decoupled paths** optimized for opposite access patterns:
- **Operational Path (`<10 ms` point lookups):** Live **vehicle device twins** and active safety alerts in a **DynamoDB single-table design**, protected by monotonic `event_ts` conditional writes so late offline tunnel replays never overwrite newer state.
- **Analytical Path (Medallion Lakehouse + OLAP):** Immutable **S3 Bronze** → event-driven **S3 Silver Parquet + Quarantine** → pull-based **self-hosted ClickHouse on Graviton EC2** (hot GP3 EBS + S3 cold tier over a private S3 Gateway Endpoint) → **Kimball star schema, KPI, and OKR marts in `dbt-clickhouse`**, orchestrated by **3 Asset-chained Airflow 3 + Astronomer Cosmos DAGs**, documented via a **live static dbt Docs site**, and visualized across **4 provisioned Grafana dashboards** separating Engineering SRE from Business & Transit Ops.

---

## System Architecture

![AWS Connected Fleet Telemetry & ClickHouse Lakehouse Architecture](docs/architecture/fleet-architecture.png)

> **Editable Draw.io Source:** [docs/architecture/system-architecture.drawio](docs/architecture/system-architecture.drawio) (open in VS Code with the Draw.io Integration extension or at [app.diagrams.net](https://app.diagrams.net/)).

<details>
<summary>Text-Based Mermaid Architecture View</summary>

```mermaid
flowchart LR
    HSL["HSL MQTT<br/>mqtt.hsl.fi:8883"] --> Bridge["fleet-bridge<br/>(live / fixture / chaos sim)"]

    subgraph AWS
        Bridge -->|HTTPS batch| APIGW["API Gateway<br/>HTTP API v2"] --> Ingest["Lambda (ARM64)<br/>ingest API"]
        Ingest -->|"PartitionKey = vehicle_id"| KDS["Kinesis Data Stream"]

        KDS -->|"partial batch failures + bisect"| Twin["Lambda (ARM64)<br/>twin consumer"]
        Twin -->|"monotonic ts condition"| DDB[("DynamoDB<br/>device twin + alerts")]
        Twin -.->|poison pills| DLQ["SQS DLQ"]
        Ingest -.->|"GET twin / fleet"| DDB

        KDS --> FH["Firehose<br/>GZIP NDJSON"] --> Bronze[("S3 Bronze")]
        Bronze -->|"S3 ObjectCreated"| Curator["Lambda (ARM64)<br/>lakehouse curator"]
        Curator --> Silver[("S3 Silver<br/>ZSTD Parquet")]
        Curator -.-> Quarantine[("S3 Quarantine")]

        subgraph VPC["Private VPC Subnet (Zero Public SSH · SSM Only)"]
            CH["ClickHouse on Graviton EC2<br/>GP3 EBS hot + S3 cold"] --> MV["Materialized views<br/>1m / 1h rollups"]
            subgraph OPS["Ops EC2 (docker/compose.ops.yml)"]
                AF["Airflow 3"] -->|"asset: raw_telemetry_events<br/>Cosmos"| DBT["dbt-clickhouse<br/>Kimball Star + KPI + OKR"]
                DBT -->|"asset: clickhouse_dbt_marts<br/>fleet_dbt_docs"| Docs["dbt Docs (nginx :8085)"]
                Graf["Grafana<br/>4 dashboards (SRE + Biz)"]
            end
        end
        Silver & Quarantine -->|"S3 Gateway Endpoint ($0 NAT)"| CH
        AF -->|"fleet_lakehouse_ingest<br/>(ClickHouse pulls S3)"| CH
        DBT --> CH
        CH -->|"analytics only"| Graf
    end
```

</details>

### End-to-End Pipeline Stage Map

| Stage | Runtime / AWS Service | Key Engineering Guarantee | Source Code |
| :--- | :--- | :--- | :--- |
| **1. Live IoT Bridge** | `fleet-bridge` CLI (`paho-mqtt` TLS, `httpx` + `tenacity`) | 1 Hz live HSL MQTT (`mqtt.hsl.fi:8883`), fixture replay & chaos simulator; deterministic SHA-256 `event_id` | [bridge/](src/fleet_telemetry/bridge/) |
| **2. Ingestion & Read API** | API Gateway HTTP API v2 → ARM64 Lambda (Powertools + X-Ray) | Pydantic v2 contract gate (`400` on invalid JSON), batched `PutRecords` partitioned by `vehicle_id` with throttle retry | [ingest_api.py](src/fleet_telemetry/lambdas/ingest_api.py) |
| **3. Operational Device Twin** | Kinesis ESM (`ReportBatchItemFailures` + `BisectBatch`) → ARM64 Lambda → DynamoDB | Monotonic `last_event_ts < :incoming_ts` guard prevents out-of-order regressions; 24h alert TTL; poison pills → SQS DLQ | [twin_consumer.py](src/fleet_telemetry/lambdas/twin_consumer.py), [twin_repository.py](src/fleet_telemetry/lambdas/twin_repository.py) |
| **4. Bronze Landing** | Kinesis Data Firehose → S3 (`bronze/hsl_hfp/dt=/hr=/`) | Immutable GZIP NDJSON with managed error prefix, SSE-KMS encryption, Glacier IR lifecycle @ 90 days | [modules/streaming](infra/terraform/modules/streaming/main.tf) |
| **5. Silver Curation & Quarantine** | S3 `ObjectCreated` → ARM64 `lakehouse_curator` Lambda → S3 Parquet | Deterministic file names from Bronze key; deduplicates by `event_id`; asserts zero silent data loss | [lakehouse_curator.py](src/fleet_telemetry/lambdas/lakehouse_curator.py), [silver_curation.py](src/fleet_telemetry/lakehouse/silver_curation.py) |
| **6. ClickHouse S3 Pull Load** | Airflow `fleet_lakehouse_ingest` DAG → ClickHouse `s3()` | Staged, per-file exactly-once loading via `lakehouse_ingest_log`, per-event dedup on write (sort-key anti-join); ClickHouse reads S3 directly with its IAM role | [fleet_lakehouse_ingest.py](airflow/dags/fleet_lakehouse_ingest.py), [fleet_ingester/](airflow/include/sql/clickhouse/fleet_ingester/) |
| **7. Rollups** | ClickHouse `ReplacingMergeTree` + `AggregatingMergeTree` MVs | Sub-100 ms 1-minute fleet rollups (`mv_fleet_1m`) and hourly vehicle safety summaries (`mv_vehicle_health_hourly`) | [01_schema.sql](clickhouse/init/01_schema.sql), [02_tiered_storage.sql](clickhouse/aws/02_tiered_storage.sql) |
| **8. Kimball Star, KPI & OKR Marts** | Airflow `fleet_dbt_transform` (Astronomer Cosmos, 15-minute cron, skips when nothing new) | Conformed dimensions & incremental facts (`insert_overwrite`), enforced contracts, generic range/grain tests; emits `clickhouse_dbt_marts` | [fleet_dbt_transform.py](airflow/dags/fleet_dbt_transform.py), [dbt/README.md](airflow/include/sql/dbt/README.md) |
| **9. Static dbt Docs Catalog** | Airflow `fleet_dbt_docs` (asset-triggered) → `nginx:1.27-alpine` (`:8085`) | Runs `dbt docs generate --static` and atomically publishes catalog + interactive lineage graph without blocking mart builds | [fleet_dbt_docs.py](airflow/dags/fleet_dbt_docs.py), [fleet_dbt_docs.md](airflow/include/docs/fleet_dbt_docs.md) |
| **10. Analytics & SRE Dashboards** | Provisioned Grafana (`grafana-clickhouse-datasource`) | 4 version-controlled dashboards separating Engineering SRE (*Platform Health & Pipeline SRE*) from Business Ops (*Command Center*, *KPIs*, *OKRs*) | [grafana/](grafana/) |

---

## Deep Dive by Subsystem

### 1. Data Contracts, Idempotency & Zero Silent Data Loss
Real-world public transit telemetry contains tunnel GPS dropouts (`lat/long = null`, `loc = "N/A"`), duplicate deliveries, late offline bursts, and occasional physically impossible sensor spikes. The platform handles these across two strict gates:
- **Structural Contract Gate (`TelemetryEventV1` in [events.py](src/fleet_telemetry/contracts/events.py)):** Validates JSON schema at the API edge (`400` on malformed payloads), normalizes timestamps to UTC, derives real-time safety alerts (`HARSH_BRAKING`, `HARSH_ACCELERATION`, `DOOR_OPEN_MOVING`, `SEVERE_DELAY`, `GPS_DEGRADED`), and computes a deterministic 24-char SHA-256 `event_id` from `(operator_id, vehicle_id, event_type, event_ts, odometer_m)`.
- **Physical & Geospatial Quality Gate ([validator.py](src/fleet_telemetry/contracts/validator.py)):** During Bronze → Silver curation, every event is checked against Helsinki geographic bounds (`59.5..61.2°N`, `23.0..26.5°E`), speed (`0..65 m/s`), acceleration (`-15..15 m/s²`), heading (`0..360°`), non-negative odometer, and clock skew. Failing rows are persisted to `quarantine/telemetry/` with `quarantine_reasons[]`; unparseable Bronze lines are preserved verbatim under `quarantine/contract_errors/`.
- **Reconciliation Invariant:** Every curation batch asserts:
  ```text
  bronze_total − contract_rejected − duplicates == silver_valid + quarantined
  ```

### 2. Operational Serving: DynamoDB Single-Table Design
Table `fleet_device_twin` (PAY_PER_REQUEST, KMS-encrypted, PITR enabled) eliminates unbounded-item anti-patterns and serves live operational lookups in single-digit milliseconds:

| Entity | Primary Key (`PK` / `SK`) | GSI1 (`GSI1PK` / `GSI1SK`) | Purpose & Guard |
| :--- | :--- | :--- | :--- |
| **Live Vehicle Twin** | `VEHICLE#<vehicle_id>` / `TWIN#LATEST` | `OPERATOR#<op>` / `MODE#<mode>#VEHICLE#<id>` | Current GPS, speed, delay, odometer & health status. Uses `ConditionExpression: attribute_not_exists(last_event_ts) OR last_event_ts < :incoming_ts` so late offline replays never regress live state. |
| **Active Safety Alert** | `VEHICLE#<vehicle_id>` / `ALERT#<code>` | — | Stores active critical/warning anomalies with automatic **24-hour DynamoDB TTL** (`ttl_epoch`). |

Operational endpoints served by [ingest_api.py](src/fleet_telemetry/lambdas/ingest_api.py):
- `POST /v1/telemetry` & `POST /v1/telemetry/batch` (up to 500 events per call)
- `GET /v1/vehicles/{vehicle_id}/twin` (single partition query returning twin + active alerts)
- `GET /v1/fleets/{operator_id}/vehicles` (operator fleet view via `GSI1`)
- `GET /v1/health`

### 3. Self-Hosted ClickHouse on AWS + S3 Lakehouse Tiering
ClickHouse runs on **a single shared AWS Graviton3 EC2 instance** (`m7g.2xlarge` in `prod`) inside a **private VPC subnet** with no public IP and port 22 closed (operators connect via AWS SSM Session Manager). Rather than paying for a second idle ClickHouse EC2 host in `dev`, environments are isolated at the **ClickHouse database/schema level** (`fleet_analytics_dev` for dev/local, `fleet_analytics` for prod, configured via `CLICKHOUSE_DATABASE`):
- **Hot/Cold Tiered Storage ([storage_s3.xml](clickhouse/config.d/storage_s3.xml), [02_tiered_storage.sql](clickhouse/aws/02_tiered_storage.sql)):** Recent partitions (last 14 days) stay on dedicated GP3 EBS (`4,000 IOPS`, `250 MB/s`) for sub-100 ms queries; older partitions move automatically via TTL to S3 cold storage using the EC2 IAM Instance Profile (`use_environment_credentials=1`, zero static AWS keys) over an **S3 Gateway VPC Endpoint** (`$0.00/GB` NAT egress).
- **Pull-Based S3 Ingestion:** Instead of pushing rows through Python, Airflow instructs ClickHouse to pull new Parquet files directly from S3 via `s3()`, snapshotting pending files into a per-run staging table (`01_stage.sql`) and committing loaded paths to `lakehouse_ingest_log` (`02_load.sql`) for per-file exactly-once semantics. Rows are **deduplicated on write**: latest version per `event_id` within the batch, then an anti-join against history on the table's full sort key (an index range read sized by the batch, not the table), so the raw table and its materialized views count each event once and no query needs `FINAL`.
- **Materialized Views:** `mv_fleet_1m` (`AggregatingMergeTree`) pre-aggregates 1-minute active vehicles, speeds, p95 delays, and critical anomaly counts on insert; `mv_vehicle_health_hourly` tracks per-vehicle odometer deltas and safety event counts.

### 4. Kimball Star Schema, KPI & OKR Warehouse (`dbt-clickhouse`)
The dbt project ([airflow/include/sql/dbt/](airflow/include/sql/dbt/README.md)) implements a strict **Kimball dimensional model** with enforced model contracts (`+contract: enforced`, `+on_schema_change: fail`), conformed `UInt64` surrogate keys, additive fact measures, and incremental models over a configurable `incremental_lookback_days` window to absorb late arrivals (`insert_overwrite` day partitions for facts and daily KPIs, `delete+insert` key merges for dimensions), so a run's cost tracks the window, not the history:

```text
staging       raw_telemetry_events (source) ─► stg_telemetry_events (UTC hygiene; no FINAL, deduped on write)
intermediate  stg_telemetry_events ─► int_telemetry_events_flagged (business flags + surrogate keys)
                                      ├─► int_vehicle_daily_activity  (incremental)
                                      └─► int_route_daily_activity    (incremental)
core (star)   int_vehicle_daily_activity ─► dim_vehicle, dim_operator, fct_vehicle_daily (all incremental)
              int_route_daily_activity   ─► dim_route, fct_route_daily (all incremental)
              date spine                 ─► dim_date
kpi           fct_route_daily   + dim_route   ─► kpi_route_on_time_daily
              fct_vehicle_daily + dim_vehicle ─► kpi_vehicle_maintenance_risk
              fct_vehicle_daily + dim_date    ─► kpi_fleet_daily
okr           kpi_fleet_daily + okr_targets (seed) ─► okr_key_results ─► okr_objective_progress
```

- **Data Quality Tests:** `not_null`, `unique`, `accepted_values`, foreign-key `relationships`, custom generic `accepted_range` and `unique_combination_of_columns` (verifying declared fact grain), plus dbt source freshness (`5 min` warn / `15 min` error).
- **OKR Scoring:** Quarterly targets live in [seeds/okr_targets.csv](airflow/include/sql/dbt/seeds/okr_targets.csv) and automatically roll up into `ON_TRACK` / `AT_RISK` / `OFF_TRACK` / `NO_DATA` objective status for Grafana.

### 5. Orchestration (`Airflow 3` + `Astronomer Cosmos`) & Observability
Three self-healing Airflow 3 DAGs orchestrate the analytical batch layer via Airflow 3 **Assets** (the streaming path stays 100% event-driven):

| DAG | Trigger | Task Flow |
| :--- | :--- | :--- |
| **`fleet_lakehouse_ingest`** ([code](airflow/dags/fleet_lakehouse_ingest.py), [doc](airflow/include/docs/fleet_lakehouse_ingest.md)) | Cron (`FLEET_INGEST_SCHEDULE`: 5 min local, 15 min AWS) | `start` → `wait_for_previous_run` (reschedule sensor) → `drop_stale_staging_tables` → `stage_new_files` (skips cleanly if no new files) → `load_staged_files` (emits `clickhouse_raw_telemetry_events`) → `log_run` (`ALL_DONE`) → `end` |
| **`fleet_dbt_transform`** ([code](airflow/dags/fleet_dbt_transform.py), [doc](airflow/include/docs/fleet_dbt_transform.md)) | Cron (`FLEET_TRANSFORM_SCHEDULE`: 15 min); `force` param for manual runs | `start` → `wait_for_previous_run` → `check_for_new_data` (short-circuit: skips when no files loaded since the last success) → `drop_stale_dbt_intermediate` → `dbt` (Cosmos `DbtTaskGroup`: 1 task per seed/model + `dbt_test`) → `log_run` (`ALL_DONE`) → `end` (emits `clickhouse_dbt_marts`) |
| **`fleet_dbt_docs`** ([code](airflow/dags/fleet_dbt_docs.py), [doc](airflow/include/docs/fleet_dbt_docs.md)) | Asset (`clickhouse_dbt_marts`) | `start` → `wait_for_previous_run` → `generate_dbt_docs` (`dbt docs generate --static` → atomic publish to nginx) → `log_run` (`ALL_DONE`) → `end` |

- **Shared Plugins (`airflow/plugins/`):** [sql_loader.py](airflow/plugins/sql_loader.py) (`read_sql`), [dag_tasks.py](airflow/plugins/dag_tasks.py) (`wait_for_previous_run`, `log_run`), [clickhouse_client.py](airflow/plugins/clickhouse_client.py) (logs every executed query with automatic S3 credential `[REDACTED]` masking), [airflow_api_client.py](airflow/plugins/airflow_api_client.py) (Airflow v2 REST API JWT client for `dag_run_log` timings), [run_log.py](airflow/plugins/run_log.py), and [dag_docs.py](airflow/plugins/dag_docs.py).
- **Dependency Isolation ([docker/airflow/Dockerfile](docker/airflow/Dockerfile)):** dbt runs inside its own `/opt/dbt-venv` virtualenv via Cosmos `dbt_executable_path` so dbt dependencies never conflict with Airflow 3.

### 6. Provisioned Grafana Dashboards (Engineering vs. Business Separation)
Four version-controlled dashboards under [grafana/dashboards/](grafana/dashboards/) separate **Platform Engineering / SRE SLIs** from **Business & Transit Operations KPIs/OKRs** (querying ClickHouse directly, with zero operational AWS credentials on the ops host):
1. **Platform Health & Pipeline SRE — Engineering ([fleet-platform-sre.json](grafana/dashboards/fleet-platform-sre.json)):** `p50`/`p95`/`p99` streaming ingestion latency, warehouse freshness lag (tuned to 5m local / 15m AWS schedule), Silver DQ pass rate & quarantine root causes, throughput by mode, S3 lakehouse files loaded, offline replay & degraded GPS rates, Airflow DAG run history + `p50`/`p95`/`p99` DAG runtime percentiles (`dag_run_log`), and active ClickHouse schema (`currentDatabase()`).
2. **Fleet Command Center — Business & Operations ([fleet-command-center.json](grafana/dashboards/fleet-command-center.json)):** Active vehicles, 3-minute On-Time SLA adherence, `p50`/`p95`/`p99` worst passenger schedule delay, critical safety vehicles & hourly safety incidents (harsh braking, door-open moving), worst-performing routes table (`p95`/`p99` tail delay), top predictive maintenance risk vehicles, and quarterly OKR progress.
3. **Fleet KPIs — Business Deep-Dive ([fleet-kpis.json](grafana/dashboards/fleet-kpis.json)):** Operational & maintenance KPIs backed by `kpi_route_on_time_daily`, `kpi_vehicle_maintenance_risk`, and `kpi_fleet_daily`.
4. **Fleet OKRs — Executive Scorecard ([fleet-okrs.json](grafana/dashboards/fleet-okrs.json)):** Period-to-date Key Result attainment vs. quarterly targets backed by `okr_key_results` and `okr_objective_progress`.

### 7. Live dbt Docs Catalog & Interactive Lineage Site (`http://localhost:8085`)
A dedicated asset-triggered DAG ([fleet_dbt_docs.py](airflow/dags/fleet_dbt_docs.py)) runs whenever `fleet_dbt_transform` updates the `clickhouse_dbt_marts` asset, executing `dbt docs generate --static` and atomically publishing a self-contained static **dbt Docs site** served by `nginx:1.27-alpine` on port `8085` (locally and VPC-internal on the AWS ops host). Decoupling catalog generation into its own DAG ensures docs rendering never blocks or fails production mart builds.

---

## Live UI Views & Screenshots

| View | Audience | URL (`make up`) |
| :--- | :--- | :--- |
| **Grafana — Platform Health & Pipeline SRE** | Engineering / SRE | `http://localhost:3000/d/fleet-platform-sre` (`p50`/`p95`/`p99` lag, freshness, DQ, `dag_run_log`, active schema) |
| **Grafana — Fleet Command Center** | Business / Transit Ops | `http://localhost:3000/d/fleet-command-center` (3m OTP SLA, `p50`/`p95`/`p99` delay, safety, maintenance risk, OKRs) |
| **Airflow 3 — Asset-Driven DAGs & Cosmos** | Data Platform | `http://localhost:8080` (`fleet_lakehouse_ingest` → `fleet_dbt_transform` → `fleet_dbt_docs`) |
| **dbt Docs — Static Catalog & Lineage** | Analytics / Stakeholders | `http://localhost:8085` (auto-published by `fleet_dbt_docs`) |
| **GitHub Actions — CI & Keyless OIDC CD** | Engineering / Reviewers | Repository **Actions** tab ([ci.yml](.github/workflows/ci.yml), [cd.yml](.github/workflows/cd.yml)) |

### Engineering / SRE — Platform Health & Pipeline SRE (Grafana)
`p50`/`p95`/`p99` streaming ingestion latency, warehouse freshness lag, Silver DQ pass rate & quarantine root causes, S3 lakehouse ingestion, Airflow `dag_run_log` SLA & duration percentiles, and active ClickHouse schema (`fleet_analytics_dev`):

![Grafana Platform Health & Pipeline SRE](docs/screenshots/grafana-platform-sre.png)

### Business & Transit Operations — Fleet Command Center (Grafana)
Active transit fleet, 3-minute On-Time SLA adherence, `p50`/`p95`/`p99` worst passenger schedule delay, hourly safety incidents, worst-performing routes (`p95`/`p99` tail delay), predictive maintenance risk vehicles, and quarterly OKR attainment:

![Grafana Fleet Command Center](docs/screenshots/grafana-command-center.png)

### Airflow 3 — Asset-Chained DAGs & Astronomer Cosmos dbt Graph
Three Airflow 3 DAGs chained automatically via Assets (`fleet_lakehouse_ingest` on 5m cron → `fleet_dbt_transform` on a 15m cron that skips when nothing new was loaded → `fleet_dbt_docs` on the `clickhouse_dbt_marts` asset):

![Airflow 3 Asset-Chained DAGs](docs/screenshots/airflow-dags.png)

![Airflow 3 fleet_dbt_transform Cosmos Graph](docs/screenshots/airflow-dbt-graph.png)

`fleet_dbt_transform` on its 15-minute schedule (`*/15 * * * *`): `check_for_new_data` gates each run, then Cosmos runs one task per seed and model before a single `dbt_test`; scheduled and manual (`force`) runs are listed side by side:

![Airflow 3 fleet_dbt_transform runs on a 15-minute schedule](docs/screenshots/airflow-dbt-transform-runs.png)

### Live dbt Docs — Interactive Kimball Warehouse Lineage (`:8085`)
End-to-end lineage from ClickHouse raw sources through staging, intermediate, Kimball star schema (`dim_*` / `fct_*`), KPI/OKR marts, and Grafana exposures:

![dbt Docs Interactive Lineage Graph](docs/screenshots/dbt-docs-lineage.png)

Each model page shows its materialization and code, here the incremental `int_route_daily_activity` and its `lookback_filter` window, with the three Grafana dashboards (Fleet Command Center, Fleet KPIs, Fleet OKRs) listed as exposures:

![dbt Docs model page for the incremental int_route_daily_activity](docs/screenshots/dbt-docs-incremental-model.png)

### GitHub Actions — CI Checks & Keyless OIDC CD
Every pull request runs lint + type-check + unit/`moto` tests, ClickHouse + LocalStack integration with dbt, Terraform `fmt`/`validate` for bootstrap, dev and prod, and the Docker Compose end-to-end test. The CD jobs (Terraform plan / apply) stay skipped until the bootstrap variables and `CD_ENABLED` are set:

![Pull request checks running](docs/screenshots/github-pr-checks-running.png)

![Pull request checks passed](docs/screenshots/github-pr-checks-passed.png)

On a push to `main`, the end-to-end job waits for the lint/test job; integration and Terraform checks run in parallel:

![CI job graph on push to main](docs/screenshots/github-ci-main-graph.png)

The end-to-end job builds the full Docker Compose stack (LocalStack, ClickHouse, Airflow, Grafana), runs the Airflow DAG integrity tests inside the Airflow image, then the end-to-end smoke test:

![CI Docker Compose end-to-end job](docs/screenshots/github-ci-e2e-job.png)

CD "Apply dev" assumes the dev apply role through GitHub OIDC (no stored AWS keys), then runs `terraform plan` and `apply` against the remote state bucket:

![CD Apply dev Terraform plan](docs/screenshots/github-cd-apply-dev-plan.png)

![CD Apply dev Terraform apply creating resources](docs/screenshots/github-cd-apply-dev-log.png)

---

## Quickstart

### Option A: Zero-Docker Local Run (\$0 AWS Spend)
```bash
make setup        # uv sync (core + platform + dev extras), Python 3.12
make env          # create .env and airflow/.env from *.example
make check        # ruff (src + tests + airflow) + mypy --strict + pytest (unit + moto AWS)
make live-burst   # stream live 1 Hz Helsinki vehicles into local Bronze/Silver/Quarantine + Twins
# Offline alternative: make sim-burst (injects duplicates, offline replays & corrupt sensors)
```

### Option B: Full Local Stack (LocalStack + ClickHouse + Airflow 3 + Grafana)
Runs the **exact same Lambda handlers, ClickHouse DDL, Airflow DAGs, dbt models, and Grafana dashboards** as AWS:

```bash
make up               # start LocalStack, ClickHouse, API, stream worker, Airflow 3 & Grafana
make stack-burst      # simulated burst -> API (:8000) -> Kinesis -> DynamoDB + Firehose -> Curator -> Silver
make stack-live-burst # live Helsinki HSL MQTT burst through the full stack
make airflow-test     # run DagBag, helper & Cosmos render tests inside the Airflow container
make e2e              # end-to-end assertions across every hop including Airflow & Grafana
make down             # stop stack and clean volumes
```

Local endpoints (credentials in `.env`; print anytime with `make urls`):
- **Grafana (4 Dashboards — Engineering SRE + Business Ops/KPIs/OKRs):** `http://localhost:3000`
- **Airflow 3:** `http://localhost:8080`
- **dbt Docs (Static Catalog & Lineage Graph):** `http://localhost:8085`
- **Ingest / Twin API:** `http://localhost:8000/v1/health`
- **ClickHouse Play UI:** `http://localhost:8123/play`

---

## Configuration Philosophy

[.env.example](.env.example) and [airflow/.env.example](airflow/.env.example) are the single sources of truth for local configuration:
- **Fail-fast everywhere:** [docker-compose.yml](docker/docker-compose.yml), [compose.ops.yml](docker/compose.ops.yml), and [profiles.yml](airflow/include/sql/dbt/profiles.yml) contain **no hidden inline defaults** (`${VAR:?}`), so missing configuration fails immediately with a clear error.
- **Hermetic unit tests:** Unit and `moto` tests never read `.env`, and automated wiring tests verify that every compose variable and DAG env var is declared in `.env.example` / `airflow/.env.example`.
- **Zero static AWS keys in production:** Local dev uses LocalStack keys or AWS SSO; CI/CD uses **GitHub OIDC**; ClickHouse and the Ops EC2 host use **IAM Instance Profiles** and **SSM Parameter Store**.

---

## Multi-Environment Terraform & Keyless OIDC CI/CD

`infra/terraform/environments/{dev,prod}` are thin roots delegating to a single composition module (`modules/platform`). `prod` provisions the shared ClickHouse EC2 instance and bootstraps both `fleet_analytics` and `fleet_analytics_dev`; `dev` sets `create_clickhouse_instance = false` and targets the `fleet_analytics_dev` schema on the shared host (eliminating a redundant ClickHouse EC2 + EBS volume in dev).

### One-Time AWS Bootstrap
```bash
cd infra/terraform/bootstrap
cp terraform.tfvars.example terraform.tfvars   # set github_repository = "<owner>/<repo>"
terraform init && terraform apply
terraform output github_variables
```
1. Export the repository variables and load them (no secrets: CI authenticates with OIDC):
   ```bash
   make github-vars ALERT_EMAIL=oncall@example.com   # -> dist/github-actions.env (git-ignored)
   gh variable set -f dist/github-actions.env
   ```
   | Variable | Source |
   | :--- | :--- |
   | `TF_STATE_BUCKET` | bootstrap output: Terraform state bucket |
   | `AWS_PLAN_ROLE_ARN_DEV`, `AWS_PLAN_ROLE_ARN_PROD` | bootstrap output: read-only plan roles (pull requests) |
   | `AWS_APPLY_ROLE_ARN_DEV`, `AWS_APPLY_ROLE_ARN_PROD` | bootstrap output: apply roles (GitHub Environments `dev` / `prod` only) |
   | `ALERT_EMAIL` | you: CloudWatch alarm email (may be empty) |
   | `CD_ENABLED` | you: `false` until you want pushes to `main` to deploy (`make github-vars ENABLE_CD=1`) |
2. Create GitHub Environments `dev` and `prod`, adding **required reviewers** and a `main`-only branch rule to `prod` (enforced at the AWS IAM OIDC trust policy level, not just YAML).
3. When you are ready to deploy on push to `main`, set `CD_ENABLED=true`.

| Workflow | Trigger | What Runs |
| :--- | :--- | :--- |
| **[CI](.github/workflows/ci.yml)** | Every push & PR | `ruff` (`src`, `tests`, `airflow`), `mypy --strict`, unit + `moto` tests, real ClickHouse + LocalStack integration + `dbt build` & source freshness, `terraform fmt`/`validate` (bootstrap/dev/prod), Lambda + ops bundles, full Docker Compose `make airflow-test` + `make e2e` |
| **[CD](.github/workflows/cd.yml)** | PR / merge to `main` / manual | PRs run read-only `terraform plan` for `dev` & `prod` into the Job Summary; merge to `main` applies `dev` → smoke-tests `/v1/health` → pauses for human approval → re-plans & applies `prod` |

### FinOps Unit Economics Summary ([docs/finops.md](docs/finops.md))
- **City Fleet (10M events/day, ~115/s):** **~\$262/month** total (Graviton3 `m7g.xlarge` ClickHouse + GP3 EBS + S3 cold tier + S3/DynamoDB Gateway Endpoints at \$0 NAT egress)—roughly **5–8x cheaper** than running Redshift Serverless continuously for 24/7 streaming telemetry.

---

## Repository Structure

```text
├── src/fleet_telemetry/
│   ├── contracts/         # Versioned Pydantic v2 HSL HFP schema, anomaly rules, Silver bounds gate
│   ├── bridge/            # Live HSL MQTT TLS client, fixture/chaos simulator, batched/retried sinks & CLI
│   ├── lambdas/           # Ingest/Read API, Kinesis Device-Twin consumer, S3 Lakehouse curator, DynamoDB repo
│   ├── lakehouse/         # Bronze/Silver/Quarantine curation (local + S3), ClickHouse migrate & local loader
│   ├── local_runtime/     # Local stand-ins running the exact AWS Lambda handlers against LocalStack
│   └── ops/               # Bronze time-partition replay & SQS DLQ inspection (`fleet-replay`)
├── airflow/
│   ├── dags/              # Airflow 3 DAGs: fleet_lakehouse_ingest, fleet_dbt_transform, fleet_dbt_docs
│   ├── plugins/           # Shared plugins: clickhouse_client (redacted logs), airflow_api_client, sql_loader, dag_tasks, run_log, dag_docs
│   ├── include/
│   │   ├── docs/          # DAG documentation loaded into Airflow UI `doc_md`
│   │   └── sql/
│   │       ├── clickhouse/# Staged S3 ingest, stale-table cleanup & dag_run_log SQL
│   │       └── dbt/       # dbt-clickhouse Kimball star schema, KPI & OKR marts, seeds, macros & tests
│   └── tests/             # DagBag integrity, Cosmos rendering & plugin unit tests (`make airflow-test`)
├── grafana/               # Provisioned ClickHouse datasource + 4 dashboards (Engineering SRE + Business Ops, KPIs, OKRs)
├── clickhouse/            # Schema DDL (ReplacingMergeTree + MVs), AWS S3 tiered storage XML & ALTERs
├── infra/terraform/       # bootstrap/ + environments/{dev,prod}/ + modules/{platform,network,streaming,dynamodb,compute,clickhouse,orchestration,observability}
├── docker/                # App & Airflow 3 Dockerfiles, local stack + ops Compose files, LocalStack init
├── scripts/               # Deterministic Lambda ARM64 bundle, ops host bundle & E2E smoke test
├── .github/               # CI, OIDC CD, reusable terraform-init action & Dependabot
├── docs/                  # Architecture diagram (.png + .drawio), live UI screenshots, FinOps cost model & operational runbook
└── tests/                 # Unit, Airflow wiring, moto AWS streaming/lakehouse & ClickHouse integration tests
```

---

## Operational & FinOps Docs
- [Design Doc](docs/design/design-doc.md) — requirements, performance targets (SLOs), decisions and rejected alternatives, and what changes at 10x / 100x
- [FinOps Cost Model](docs/finops.md) — unit economics across 3 scales, S3 Gateway Endpoint savings, shared ClickHouse schema isolation (`fleet_analytics_dev` vs `fleet_analytics`), and ClickHouse vs Redshift Serverless comparison
- [Incident, Backfill & Deployment Runbook](docs/runbooks/incident-and-backfill-runbook.md) — Kinesis lag triage, DLQ inspection, curator recovery, ClickHouse/SSM tunneling, historical backfills & CD rollback
