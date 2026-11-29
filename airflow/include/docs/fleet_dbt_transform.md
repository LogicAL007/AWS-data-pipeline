# fleet_dbt_transform

Rebuilds and tests the dbt models in ClickHouse every 15 minutes, when new telemetry has been loaded.

## When it runs
On a cron schedule (`FLEET_TRANSFORM_SCHEDULE` in `airflow/.env`, every 15 minutes by default),
not after every ingest load: transforming in 15-minute batches keeps dbt's fixed per-run cost
independent of how often files land. `check_for_new_data` skips the rest of the run when
`fleet_lakehouse_ingest` has loaded no files since the last successful transform. To run dbt
anyway (for example after changing a model), trigger the DAG with the `force` param set to `true`.

## Steps
```text
start -> wait_for_previous_run -> check_for_new_data -> drop_stale_dbt_intermediate -> dbt -> log_run -> end
```

| Task | What it does |
| :--- | :--- |
| `start` | Marks the beginning of the run. |
| `wait_for_previous_run` | Waits until the previous run of this DAG has finished, whatever its outcome. |
| `check_for_new_data` | Continues if `force` is set or `lakehouse_ingest_log` has files newer than the start of the last successful run in `dag_run_log`. Otherwise every later task (including `log_run` and `end`) is skipped, so skipped runs write no log row and emit no asset event. |
| `drop_stale_dbt_intermediate` | Drops temporary tables and views an interrupted dbt run left behind (`__dbt_tmp`, `__dbt_backup`, `__dbt_new_data_*`). Model tables are never touched. |
| `dbt` | Astronomer Cosmos task group: one task per seed (`<seed>_seed`) and model (`<model>_run`), then a single `dbt_test` task that runs every test after all models are built. |
| `log_run` | Runs even if dbt failed. Saves one row for the whole DAG run to `dag_run_log` (state, start, end, duration, failed tasks), then fails if any task failed. |
| `end` | Marks the end of the run and updates the `clickhouse_dbt_marts` asset to trigger `fleet_dbt_docs`. Only succeeds if `log_run` did. |

## dbt models
Kimball dimensional model: a star schema of conformed dimensions and facts, with the consumer
marts split into KPIs (business metrics) and OKRs (objectives and key results against targets).

| Layer | Models |
| :--- | :--- |
| seed | `okr_targets` (OKR targets per key result and quarter, `seeds/okr_targets.csv`) |
| staging | `stg_telemetry_events` |
| intermediate | `int_telemetry_events_flagged` (flags + surrogate keys), `int_vehicle_daily_activity`, `int_route_daily_activity` |
| core: dimensions | `dim_date`, `dim_operator`, `dim_vehicle`, `dim_route` |
| core: facts | `fct_vehicle_daily` (vehicle x day), `fct_route_daily` (route x day) |
| kpi | `kpi_route_on_time_daily`, `kpi_vehicle_maintenance_risk`, `kpi_fleet_daily` |
| okr | `okr_key_results`, `okr_objective_progress` |

Models that grow with history are incremental, so their cost depends on the lookback window
(`incremental_lookback_days`), not on the table size. The exceptions are `kpi_vehicle_maintenance_risk`
(a lifetime score, rebuilt from the vehicle x day fact) and the small `dim_date` and OKR tables.

- `int_*_daily_activity`, both facts, `kpi_route_on_time_daily` and `kpi_fleet_daily` replace their most
  recent daily partitions (`insert_overwrite`).
- `dim_vehicle`, `dim_route` and `dim_operator` re-merge only the keys active in the window with their
  existing rows and replace those keys (`delete+insert`).

Re-running gives the same result. `stg_telemetry_events` reads the raw table without `FINAL`: the
ingest load already deduplicates on write.

## When something fails
A failed model stops the models that depend on it. Tests run only after every model is built, so a
failing test marks the run failed but does not stop any model. Fix the data or the model, then clear
the failed task. Tasks retry twice with exponential backoff (`log_run` once). Only one run is active at a time,
and a run times out after 30 minutes.

## Query log
Each cleanup statement is printed in its task log as it runs; dbt's compiled SQL is under the dbt
task's *Rendered Templates*.

## Files
dbt project: `include/sql/dbt/`. Cleanup and run-log queries: `include/sql/clickhouse/`.
