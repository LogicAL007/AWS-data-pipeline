# fleet_lakehouse_ingest

Loads new Silver and Quarantine Parquet files from S3 into ClickHouse, each file once.

## When it runs
On the cron in `FLEET_INGEST_SCHEDULE` (every 5 minutes locally, every 15 minutes in AWS).

## Steps
```text
start -> wait_for_previous_run -> drop_stale_staging_tables -> stage_new_files -> load_staged_files
    -> log_run -> end
```

| Task | What it does |
| :--- | :--- |
| `start` | Marks the beginning of the run. |
| `wait_for_previous_run` | Waits until the previous run of this DAG has finished, whatever its outcome. |
| `drop_stale_staging_tables` | Drops staging tables left by earlier runs (the only place they are dropped). |
| `stage_new_files` | Records today's and yesterday's (UTC) not-yet-loaded files in a staging table named after the run. Skipped when there is nothing new. |
| `load_staged_files` | Loads exactly those files into `raw_telemetry_events` and `quarantined_telemetry_events`, then records them in `lakehouse_ingest_log`. Success updates the asset that starts `fleet_dbt_transform`. |
| `log_run` | Saves one row for the whole DAG run to `dag_run_log` (state, start, end, duration, failed tasks), then fails if any task failed. |
| `end` | Marks the end of the run. Only succeeds if `log_run` did. |

## Safe to re-run
A retry rebuilds the same staging table, and files already in `lakehouse_ingest_log` are never read
again. ClickHouse reads S3 itself. Each task retries twice with exponential backoff (`log_run`
once). Only one run is active at a time, and a run times out after 20 minutes.

## Query log
Every ClickHouse statement a task runs is printed in its task log as it runs. S3 keys are redacted.

## Files
Queries: `include/sql/clickhouse/`.
