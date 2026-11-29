-- Files snapshotted by this run, per layer (fleet_lakehouse_ingest: stage_new_files)
SELECT
    layer,
    count() AS files
FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}
GROUP BY layer;
