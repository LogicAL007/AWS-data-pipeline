-- One row per DAG run, written by each DAG's log_run task. Created on first use.
-- ReplacingMergeTree(logged_at) keeps the latest row per run, so a retried log_run overwrites.
CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.dag_run_log
(
    dag_id LowCardinality(String),
    run_id String,
    run_type LowCardinality(String),
    state LowCardinality(String),
    start_date Nullable(DateTime64(3, 'UTC')),
    end_date Nullable(DateTime64(3, 'UTC')),
    duration_sec Nullable(Float64),
    failed_tasks Array(String),
    logged_at DateTime64(3, 'UTC') DEFAULT now64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(logged_at)
ORDER BY (dag_id, run_id);
