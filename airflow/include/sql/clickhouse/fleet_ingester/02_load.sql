DROP TABLE IF EXISTS {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}_events;

CREATE TABLE {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}_events
ENGINE = MergeTree()
ORDER BY (operator_id, transport_mode, vehicle_id, event_ts, event_id)
AS
SELECT
    event_id,
    schema_version,
    event_type,
    transport_mode,
    operator_id,
    vehicle_id,
    route_id,
    route_short_name,
    direction_id,
    headsign,
    event_ts,
    ingested_ts,
    assumeNotNull(latitude) AS latitude,
    assumeNotNull(longitude) AS longitude,
    speed_mps,
    speed_kph,
    acceleration_mps2,
    heading_deg,
    odometer_m,
    delay_sec,
    CAST(door_open, 'Nullable(UInt8)') AS door_open,
    location_source,
    occupancy_level,
    toUInt8(is_offline_replay) AS is_offline_replay,
    anomaly_codes,
    toUInt8(has_critical_anomaly) AS has_critical_anomaly
FROM
    s3(
        '{{SILVER_URL}}/dt={{DT_GLOB}}/*.parquet'{{S3_AUTH}}, 'Parquet',
        'event_id String, schema_version String, event_type String, transport_mode String,
     operator_id String, vehicle_id String, route_id String, route_short_name String,
     direction_id String, headsign String, event_ts DateTime64(3, \'UTC\'),
     ingested_ts DateTime64(3, \'UTC\'), latitude Nullable(Float64), longitude Nullable(Float64),
     speed_mps Nullable(Float32), speed_kph Nullable(Float32), acceleration_mps2 Nullable(Float32),
     heading_deg Nullable(Int16), odometer_m Nullable(Int64), delay_sec Nullable(Int32),
     door_open Nullable(Bool), location_source String, occupancy_level Nullable(Int16),
     is_offline_replay Bool, anomaly_codes Array(String), has_critical_anomaly Bool'
    )
WHERE _path IN (
    SELECT path FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}
    WHERE layer = 'silver'
)
AND _path NOT IN (
    SELECT path FROM {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log
    WHERE layer = 'silver'
)
ORDER BY ingested_ts DESC
LIMIT 1 BY event_id;

INSERT INTO {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
SELECT *
FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}_events
WHERE (operator_id, transport_mode, vehicle_id, event_ts, event_id) NOT IN (
    SELECT operator_id, transport_mode, vehicle_id, event_ts, event_id
    FROM {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
    WHERE (operator_id, transport_mode, vehicle_id, event_ts, event_id) IN (
        SELECT operator_id, transport_mode, vehicle_id, event_ts, event_id
        FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}_events
    )
);

INSERT INTO {{CLICKHOUSE_DATABASE}}.quarantined_telemetry_events
SELECT
    event_id,
    vehicle_id,
    operator_id,
    event_ts,
    ingested_ts,
    quarantine_reasons,
    raw_payload
FROM
    s3(
        '{{QUARANTINE_URL}}/dt={{DT_GLOB}}/*.parquet'{{S3_AUTH}}, 'Parquet',
        'event_id String, vehicle_id String, operator_id String, event_ts DateTime64(3, \'UTC\'),
     ingested_ts DateTime64(3, \'UTC\'), quarantine_reasons Array(String), raw_payload String'
    )
WHERE _path IN (
    SELECT path FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}
    WHERE layer = 'quarantine'
)
AND _path NOT IN (
    SELECT path FROM {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log
    WHERE layer = 'quarantine'
);

INSERT INTO {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log (layer, path, run_id)
SELECT
    layer,
    path,
    '{{RUN_ID}}'
FROM {{CLICKHOUSE_DATABASE}}.{{STAGE_TABLE}}
WHERE (layer, path) NOT IN (SELECT
    layer,
    path
FROM {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log);
