# Operational Runbook: Streaming Lag, DLQ Poison Pills & Lakehouse Backfills

## 1. Alarm: `kinesis-iterator-lag` (`GetRecords.IteratorAgeMilliseconds > 60000`)

**Impact:** Live Device Twin map lags real-world Helsinki vehicles by >60s.

**Triage Steps:**
1. Check `TwinWriteTransientErrors` and `DynamoDB ThrottledRequests` in CloudWatch.
2. Check if a single shard is hot (inspect `IncomingRecords` per shard). Verify producers are partitioning by `vehicle_id` (not a constant key).
3. Inspect Lambda concurrent executions and `twin_consumer` duration p99.
4. **Mitigation:** Increase `ParallelizationFactor` (up to 10 concurrent consumers per shard) on `aws_lambda_event_source_mapping.kinesis_to_twin`, or split shards if stream is in `PROVISIONED` mode.

---

## 2. Alarm: `dlq-non-empty` (`ApproximateNumberOfMessagesVisible > 0`)

**Impact:** Malformed payloads or unrecoverable records were quarantined to SQS DLQ rather than stalling Kinesis shards.

**Triage & Recovery:**
1. Non-destructively inspect the poison pills:
   ```bash
   uv run fleet-replay dlq-inspect
   ```
2. Check `error_type`:
   - `CONTRACT_ERROR`: Upstream HSL HFP schema changed (e.g., new field type or enum). Update `src/fleet_telemetry/contracts/events.py`, merge (CD applies dev, then prod after approval), and re-drive messages.
   - Transient downstream outage: Verify DynamoDB health, then redrive DLQ back into Kinesis.

---

## 3. Alarms: `lakehouse-curator-errors` / `curator-dlq-non-empty`

**Impact:** New Bronze objects are not reaching Silver, so ClickHouse and the dbt marts go stale
(the live device twins in DynamoDB are unaffected). S3 notifications retry twice, then land in
the curator DLQ with the original S3 event.

**Triage & Recovery:**
1. Check the curator logs: `aws logs tail /aws/lambda/fleet-<env>-lakehouse-curator --since 1h`.
   `Bronze-to-Silver reconciliation mismatch` means a bug, not bad data: bad records are
   quarantined, never raised.
2. After fixing and deploying, re-curate the affected Bronze prefix (idempotent: output files are
   named from the Bronze key, so re-runs overwrite rather than duplicate):
   ```bash
   S3_LAKEHOUSE_BUCKET=<bucket> uv run fleet-curate --source s3 --s3-prefix bronze/hsl_hfp/dt=2026-06-06/
   ```
3. Purge the curator DLQ once the prefix is re-curated.

---

## 4. ClickHouse not receiving new Silver files (Grafana *Load lag* red, dbt source freshness failing)

Airflow's `fleet_lakehouse_ingest` DAG loads new Parquet files from S3 (every 15 minutes in AWS,
every 5 minutes locally; SQL in `airflow/include/sql/clickhouse/fleet_ingester/01_stage.sql` + `fleet_ingester/02_load.sql`). Each file is recorded in
`fleet_analytics.lakehouse_ingest_log` and loaded once. Runs with nothing new show as *skipped*.

1. Open Airflow (section 6). If `stage_new_files` or `load_staged_files` is **failed**, read its log: ClickHouse
   unreachable, or S3 access denied for the ClickHouse instance role.
2. If every run is **skipped**, no new Silver files are arriving. Check the curator (section 3) and
   Firehose delivery to `bronze/hsl_hfp/`.
3. Check recent runs and what ClickHouse has loaded:
   ```bash
   clickhouse-client -q "SELECT run_id, state, duration_sec, failed_tasks FROM fleet_analytics.dag_run_log FINAL WHERE dag_id = 'fleet_lakehouse_ingest' ORDER BY start_date DESC LIMIT 20"
   ```
   ```bash
   clickhouse-client -q "SELECT layer, count(), max(ingested_at) FROM fleet_analytics.lakehouse_ingest_log GROUP BY layer"
   ```
4. To load immediately, trigger the DAG from the UI. Break-glass without Airflow: on the ClickHouse
   host, `sudo /opt/fleet/silver_ingest.sh`. It runs the same SQL, so it is safe to run alongside
   Airflow.

Stale dbt marts while ClickHouse is fresh means `fleet_dbt_transform` failed. Cosmos gives one task per
model (the failed task names it) and one `dbt_test` task that runs after all models, so a test failure
does not stop models from rebuilding. The SQL each task ran is in its task log (dbt: *Rendered Templates*). Fix the
data or the model, then clear the failed task.

---

## 5. Procedure: Safe Bronze-to-Silver Historical Backfill

S3 Bronze is immutable, and both ClickHouse (`ReplacingMergeTree(ingested_ts)`) and DynamoDB (`ConditionExpression: last_event_ts < :incoming_ts`) are strictly **idempotent**. So backfilling a date partition never creates duplicates or regresses live vehicle state.

1. Re-curate the Bronze arrival-date partition into Silver (idempotent file names):
   ```bash
   S3_LAKEHOUSE_BUCKET=<bucket> uv run fleet-curate --source s3 --s3-prefix bronze/hsl_hfp/dt=2026-06-06/
   # or replay it back into Kinesis (within retention or from the Bronze archive)
   uv run fleet-replay bronze-replay --dt 2026-06-06 --target kinesis
   ```
2. Load into ClickHouse. Silver file names are deterministic, and anything already in
   `lakehouse_ingest_log` is never re-read. Files the backfill *newly* produced for recent dates
   (yesterday/today) are picked up by the next `fleet_lakehouse_ingest` run (trigger it from the
   Airflow UI). For older event dates, run the break-glass script on the ClickHouse host with a wider
   window: set `DT_GLOB='{2026-06-05,2026-06-06,2026-06-07}'` in `/opt/fleet/silver_ingest.sh`. To
   re-load a file that was already loaded, first delete its row from `lakehouse_ingest_log`. Re-loading
   is safe: the load deduplicates on write (sort-key anti-join), so it only inserts events that are
   not already in `raw_telemetry_events`, and the materialized views never see a duplicate.
3. Rebuild the incremental dbt models (dates older than `incremental_lookback_days` need a full refresh):
   ```bash
   uvx --from 'dbt-core~=1.12.0' --with 'dbt-clickhouse~=1.10.0' dbt build --project-dir airflow/include/sql/dbt --profiles-dir airflow/include/sql/dbt \
       --full-refresh --select tag:intermediate tag:marts
   ```
   Or let Airflow do it: trigger `fleet_dbt_transform` with the `force` param set to `true` (no full
   refresh; covers dates inside the lookback window).
4. If rows ever reached `raw_telemetry_events` twice (before write-time dedup, or through the direct
   push loader), the 1-minute and hourly rollups over-count, because materialized views fire on every
   insert. Rebuild them from the deduplicated raw table: `OPTIMIZE TABLE raw_telemetry_events FINAL`,
   `TRUNCATE` `agg_fleet_1m` and `agg_vehicle_health_hourly`, then re-run each view's `SELECT` from
   `clickhouse/init/01_schema.sql` as `INSERT INTO <agg table> SELECT ... FROM raw_telemetry_events`.

---

## 6. Airflow, Grafana and ClickHouse Access (Zero Public SSH)

Airflow and Grafana run on the private ops host (`ops_instance_id` output). Their admin passwords
are in SSM Parameter Store (`airflow_admin_password_ssm_parameter`,
`grafana_admin_password_ssm_parameter`):

```bash
aws ssm start-session --target <ops_instance_id> --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8080"],"localPortNumber":["8080"]}'   # Airflow  -> http://localhost:8080
aws ssm start-session --target <ops_instance_id> --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["3000"],"localPortNumber":["3000"]}'   # Grafana  -> http://localhost:3000
```
On the host itself: `systemctl status fleet-ops`, then
`cd /opt/fleet-platform && docker compose -f docker/compose.ops.yml --env-file .env ps`.
Merging a change to DAGs, dbt or dashboards ships a new ops bundle, and Terraform replaces the
host. Airflow run history does not carry over; every DAG, dashboard and setting is code.

ClickHouse:

ClickHouse runs in a **private VPC subnet** with no public IP and port 22 closed. Connect securely via AWS Systems Manager (SSM). The `fleet_admin` password is in SSM Parameter Store (Terraform output `clickhouse_admin_password_ssm_parameter`):

```bash
# Port-forward ClickHouse HTTP (8123) over SSM Session Manager
aws ssm start-session \
  --target <clickhouse_instance_id> \
  --document-name AWS-StartPortForwardingSession \
  --parameters '{"portNumber":["8123"],"localPortNumber":["8123"]}'
```

```bash
# Then point dbt (or a local Grafana) at the tunnel
export CLICKHOUSE_HOST=localhost CLICKHOUSE_USER=fleet_admin
export CLICKHOUSE_PASSWORD="$(aws ssm get-parameter --with-decryption \
  --name /fleet-<env>/clickhouse/fleet_admin_password --query Parameter.Value --output text)"
make dbt-build
```

---

## 7. Deployments & Rollback (CD pipeline)

- Every merge to `main` runs `.github/workflows/cd.yml`: **apply dev**, smoke-test the API, then
  **apply prod** after a reviewer approves the `prod` GitHub Environment. Lambda code ships as the
  Lambda bundle. DAGs, dbt and Grafana dashboards ship as the ops bundle, which replaces the ops host.
- **Rollback:** revert the offending commit and merge. The pipeline re-applies the previous
  configuration and Lambda bundle. State history is kept by S3 versioning on the state bucket.
- **Emergency stop:** set repository variable `CD_ENABLED=false`. Plans keep running on PRs, but
  nothing is applied.
- **Stuck lock:** S3-native locking writes `<key>.tflock` next to the state file. Confirm no
  apply job is running, then `terraform force-unlock <LOCK_ID>`.
