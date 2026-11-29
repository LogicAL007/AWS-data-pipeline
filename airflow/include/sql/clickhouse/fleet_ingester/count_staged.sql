-- Files snapshotted by this run, per layer (fleet_lakehouse_ingest: stage_new_files)
SELECT
    layer,
    count() AS files
FROM fleet_analytics.{{STAGE_TABLE}}
GROUP BY layer;
