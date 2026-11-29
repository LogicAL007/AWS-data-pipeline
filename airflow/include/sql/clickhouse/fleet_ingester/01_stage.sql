DROP TABLE IF EXISTS fleet_analytics.{{STAGE_TABLE}};

CREATE TABLE fleet_analytics.{{STAGE_TABLE}}
(
    layer LowCardinality(String),
    path String
)
ENGINE = MergeTree()
ORDER BY (layer, path);

INSERT INTO fleet_analytics.{{STAGE_TABLE}} (layer, path)
SELECT DISTINCT
    'silver',
    _path
FROM s3('{{SILVER_URL}}/dt={{DT_GLOB}}/*.parquet'{{S3_AUTH}}, 'Parquet', 'event_id String')
WHERE _path NOT IN (
    SELECT path FROM fleet_analytics.lakehouse_ingest_log
    WHERE layer = 'silver'
);

INSERT INTO fleet_analytics.{{STAGE_TABLE}} (layer, path)
SELECT DISTINCT
    'quarantine',
    _path
FROM s3('{{QUARANTINE_URL}}/dt={{DT_GLOB}}/*.parquet'{{S3_AUTH}}, 'Parquet', 'event_id String')
WHERE _path NOT IN (
    SELECT path FROM fleet_analytics.lakehouse_ingest_log
    WHERE layer = 'quarantine'
);
