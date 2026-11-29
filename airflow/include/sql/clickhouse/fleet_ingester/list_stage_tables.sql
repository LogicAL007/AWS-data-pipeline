-- Leftover per-run staging tables (fleet_lakehouse_ingest: drop_stale_staging_tables)
SELECT name
FROM system.tables
WHERE database = 'fleet_analytics' AND startsWith(name, 'lakehouse_ingest_stage_');
