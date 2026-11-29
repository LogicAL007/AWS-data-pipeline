# dbt — fleet_telemetry_analytics

Lives in `airflow/include/sql/dbt/`, the standard Airflow include folder, mounted into the image at
`/opt/airflow/include/sql/dbt`.

dbt-clickhouse project over the ClickHouse tables loaded from the S3 lakehouse, modelled the
**Kimball** way: a star schema of conformed dimensions and facts at a declared grain, with the
consumer marts split into **KPIs** (business metrics) and **OKRs** (objectives and key results
scored against targets).

```text
staging       raw_telemetry_events (source) ─► stg_telemetry_events
intermediate  stg_telemetry_events ─► int_telemetry_events_flagged (flags + surrogate keys)
                                      ├► int_vehicle_daily_activity
                                      └► int_route_daily_activity
core (star)   int_vehicle_daily_activity ─► dim_vehicle, dim_operator, fct_vehicle_daily
              int_route_daily_activity   ─► dim_route, fct_route_daily
              date spine                 ─► dim_date
kpi           fct_route_daily   + dim_route   ─► kpi_route_on_time_daily
              fct_vehicle_daily + dim_vehicle ─► kpi_vehicle_maintenance_risk
              fct_vehicle_daily + dim_date    ─► kpi_fleet_daily
okr           kpi_fleet_daily + okr_targets (seed) ─► okr_key_results ─► okr_objective_progress
```

| Layer | Purpose | Materialization | Notes |
| :--- | :--- | :--- | :--- |
| `staging/` | Clean only: `''` → `NULL`, ingestion lag. No `FINAL`: the ingest load deduplicates on write | view | No business rules |
| `intermediate/` | Business flags and conformed surrogate keys (event grain); vehicle × day and route × day rollups | view; the two `*_daily_activity` models are incremental | Rules and keys exist once, every mart reuses them |
| `marts/core/` | **Kimball star schema**: `dim_date`, `dim_operator`, `dim_vehicle`, `dim_route` (type 1) and the periodic snapshot facts `fct_vehicle_daily`, `fct_route_daily` | facts: incremental `insert_overwrite`; dims: incremental `delete+insert` on the surrogate key; `dim_date`: table | Facts hold surrogate keys + additive measures; dimensions hold attributes |
| `marts/kpi/` | **KPIs** for one audience each: route on-time SLA (operations), maintenance risk (maintenance), fleet daily (management) | table | Ratios are computed here from the facts' additive sums; the two daily KPIs are incremental |
| `marts/okr/` | **OKRs**: each key result's period-to-date actual vs its target, rolled up to objectives | table | Targets live in [seeds/okr_targets.csv](seeds/okr_targets.csv) |

All marts have **enforced contracts**: column names and ClickHouse types are a published interface
(the Grafana *Fleet KPIs* and *Fleet OKRs* dashboards read the KPI and OKR marts).

### Kimball conventions

- **Grain first:** every fact declares its grain, and a `unique_combination_of_columns` test checks it.
- **Surrogate keys:** `date_key` is `YYYYMMDD`. The other keys are a `UInt64` hash of the natural key, built
  by the [`surrogate_key`](macros/surrogate_key.sql) macro in `int_telemetry_events_flagged`, so every fact
  and dimension uses the same key. A `relationships` test checks each fact's foreign keys.
- **Additive measures:** facts store sums and counts (plus `sum`/`count` pairs for averages), so a KPI or
  OKR can re-aggregate any period as a ratio of sums. `distinct_vehicles` and `p95_worst_delay_sec` are only
  valid at their fact's grain.
- **Type 1 dimensions:** attributes take the latest observed value (no history).

### OKRs

Each row of `seeds/okr_targets.csv` is one key result for one period: `objective_id`, `objective`,
`key_result_id`, `key_result`, `metric` (a `kpi_fleet_daily` metric), `direction`
(`higher_is_better` / `lower_is_better`), `target_value`, `period_start` and `period_end`.
`okr_key_results` gives each one an `attainment_pct` (100 = met) and a `status`:
`ON_TRACK`, `AT_RISK` (at or above var `okr_at_risk_min_attainment_pct`), `OFF_TRACK` or `NO_DATA`.
`okr_objective_progress` takes each objective's worst status. To set next quarter's OKRs, add rows to the
CSV; they are loaded on the next run.

## Configs

- **Project level** ([dbt_project.yml](dbt_project.yml)):
  - Per-layer materialization, tags (`seeds`, `staging`, `intermediate`, `marts`, plus `core` / `kimball`, `kpi` and `okr`) and docs colours.
  - `+on_schema_change: fail` and `+contract: enforced` on marts.
  - `require-dbt-version`, and test severity defaults.
- **Business rules as `vars`:**
  - `late_threshold_sec` / `severe_late_threshold_sec`: on-time SLA cut-offs.
  - `incremental_lookback_days`: how many trailing days incremental runs re-process.
  - `maintenance_risk`: risk-score weights and tier cut-offs.
  - `date_spine_start`: the first day in `dim_date`.
  - `okr_at_risk_min_attainment_pct`: the `AT_RISK` / `OFF_TRACK` boundary.
- **Model level** (`config()` blocks):
  - ClickHouse `order_by` and `partition_by`.
  - Date-partitioned models (daily intermediates, facts, daily KPIs) use `incremental_strategy='insert_overwrite'` with `partition_by='event_date'`.
  - Dimensions use `incremental_strategy='delete+insert'` with `unique_key=<surrogate key>`: each run re-aggregates only the keys active in the window, merges them with their existing rows (so `first_seen` keeps the full history) and replaces those keys with ClickHouse lightweight deletes.
  - Each run rebuilds the last `incremental_lookback_days` days in full and swaps those day partitions in, so late or offline replays are absorbed. [`lookback_filter`](macros/lookback_filter.sql) does the filtering.
- **Seed:** `okr_targets` with explicit ClickHouse `column_types` ([seeds/_seeds.yml](seeds/_seeds.yml)).
- **Tests:**
  - Built-in `not_null`, `unique`, `accepted_values` and `relationships` tests.
  - Two project generic tests: [`accepted_range`](tests/generic/accepted_range.sql) and [`unique_combination_of_columns`](tests/generic/unique_combination_of_columns.sql), which check each model's grain.
  - Source freshness on `raw_telemetry_events`.
- **Exposures:** the three Grafana dashboards (Fleet Command Center, Fleet KPIs, Fleet OKRs) and the marts each one reads.

## Orchestration

Airflow runs this project through [Astronomer Cosmos](https://github.com/astronomer/astronomer-cosmos)
([fleet_dbt_transform.py](../../../dags/fleet_dbt_transform.py)):
- The Cosmos `DbtTaskGroup` sits between the DAG's own steps: wait for the previous run and drop
  leftover dbt temp relations before it; record the DAG run in `dag_run_log` (`log_run`) after it.
- Each model and seed becomes one Airflow task; a single `dbt_test` task runs all tests after every model is
  built (`TestBehavior.AFTER_ALL`), so a failing test fails the run without blocking models.
- The DAG is scheduled on the `clickhouse_raw_telemetry_events` asset, so it runs each time
  `fleet_lakehouse_ingest` loads new files.
- dbt runs from its own virtualenv (`dbt_executable_path`), with this `profiles.yml`.

`make dbt-build` remains for local development.

## Commands

```bash
make dbt-build                                    # build + test everything, then source freshness
uvx --from 'dbt-core~=1.12.0' --with 'dbt-clickhouse~=1.10.0' dbt build --project-dir airflow/include/sql/dbt --profiles-dir airflow/include/sql/dbt \
    --select tag:kpi                              # one layer (or tag:core, tag:okr)
    --full-refresh                                # after a backfill older than the lookback, or a schema change
    --vars '{incremental_lookback_days: 7}'       # wider late-data window
```
