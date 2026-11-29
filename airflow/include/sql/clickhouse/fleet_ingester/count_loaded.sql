-- Distinct files this run recorded as loaded, per layer (fleet_lakehouse_ingest: load_staged_files)
SELECT
    layer,
    uniqExact(path) AS files
FROM {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log
WHERE run_id = '{{RUN_ID}}'
GROUP BY layer;
