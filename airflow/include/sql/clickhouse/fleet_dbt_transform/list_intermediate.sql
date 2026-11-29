-- Temporary relations dbt-clickhouse leaves behind when a run is interrupted
-- (fleet_dbt_transform: drop_stale_dbt_intermediate). Never model tables.
SELECT
    name,
    if(endsWith(engine, 'View'), 'VIEW', 'TABLE') AS kind
FROM system.tables
WHERE
    database = '{{CLICKHOUSE_DATABASE}}'
    AND (name LIKE '%\_\_dbt\_tmp%' OR name LIKE '%\_\_dbt\_backup%' OR name LIKE '%\_\_dbt\_new\_data%');
