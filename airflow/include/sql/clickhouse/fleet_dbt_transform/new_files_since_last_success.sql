-- Files loaded since the start of the last successful transform (fleet_dbt_transform: check_for_new_data).
-- No successful run yet: the watermark is the epoch, so every loaded file counts.
SELECT count()
FROM {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log
WHERE ingested_at > (
    SELECT coalesce(max(start_date), toDateTime64(0, 3, 'UTC'))
    FROM {{CLICKHOUSE_DATABASE}}.dag_run_log FINAL
    WHERE dag_id = 'fleet_dbt_transform' AND state = 'success'
);
