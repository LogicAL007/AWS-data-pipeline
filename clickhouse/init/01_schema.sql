CREATE DATABASE IF NOT EXISTS {{CLICKHOUSE_DATABASE}};

-- 1. Core curated telemetry (ReplacingMergeTree collapses at-least-once duplicates by sort key)
CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
(
    event_id              String,
    schema_version        LowCardinality(String),
    event_type            LowCardinality(String),
    transport_mode        LowCardinality(String),
    operator_id           LowCardinality(String),
    vehicle_id            String,
    route_id              LowCardinality(String),
    route_short_name      LowCardinality(String),
    direction_id          LowCardinality(String),
    headsign              String,
    event_ts              DateTime64(3, 'UTC'),
    ingested_ts           DateTime64(3, 'UTC'),
    latitude              Float64,
    longitude             Float64,
    speed_mps             Nullable(Float32),
    speed_kph             Nullable(Float32),
    acceleration_mps2     Nullable(Float32),
    heading_deg           Nullable(Int16),
    odometer_m            Nullable(Int64),
    delay_sec             Nullable(Int32),
    door_open             Nullable(UInt8),
    location_source       LowCardinality(String),
    occupancy_level       Nullable(Int16),
    is_offline_replay     UInt8,
    anomaly_codes         Array(LowCardinality(String)),
    has_critical_anomaly  UInt8
)
ENGINE = ReplacingMergeTree(ingested_ts)
PARTITION BY toYYYYMM(event_ts)
ORDER BY (operator_id, transport_mode, vehicle_id, event_ts, event_id);

-- 2. Quarantined telemetry audit table (Silver data-quality gate)
CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.quarantined_telemetry_events
(
    event_id            String,
    vehicle_id          String,
    operator_id         LowCardinality(String),
    event_ts            DateTime64(3, 'UTC'),
    ingested_ts         DateTime64(3, 'UTC'),
    quarantine_reasons  Array(LowCardinality(String)),
    raw_payload         String
)
ENGINE = ReplacingMergeTree(ingested_ts)
PARTITION BY toYYYYMM(ingested_ts)
ORDER BY (operator_id, event_id);


CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.lakehouse_ingest_log
(
    layer        LowCardinality(String),
    path         String,
    run_id       String,
    ingested_at  DateTime('UTC') DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (layer, path);


CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.agg_fleet_1m
(
    bucket_1m             DateTime('UTC'),
    operator_id           LowCardinality(String),
    transport_mode        LowCardinality(String),
    route_short_name      LowCardinality(String),
    event_count           AggregateFunction(count),
    active_vehicles       AggregateFunction(uniqExact, String),
    avg_speed_kph         AggregateFunction(avg, Nullable(Float32)),
    max_speed_kph         AggregateFunction(max, Nullable(Float32)),
    avg_delay_sec         AggregateFunction(avg, Nullable(Int32)),
    p95_late_delay_sec    AggregateFunction(quantile(0.05), Nullable(Int32)),
    critical_anomalies    AggregateFunction(sum, UInt64),
    offline_replays       AggregateFunction(sum, UInt64)
)
ENGINE = AggregatingMergeTree()
PARTITION BY toYYYYMM(bucket_1m)
ORDER BY (operator_id, transport_mode, route_short_name, bucket_1m);

CREATE MATERIALIZED VIEW IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.mv_fleet_1m
TO {{CLICKHOUSE_DATABASE}}.agg_fleet_1m
AS
SELECT
    toStartOfMinute(event_ts)                         AS bucket_1m,
    operator_id,
    transport_mode,
    route_short_name,
    countState()                                      AS event_count,
    uniqExactState(vehicle_id)                        AS active_vehicles,
    avgState(speed_kph)                               AS avg_speed_kph,
    maxState(speed_kph)                               AS max_speed_kph,
    avgState(delay_sec)                               AS avg_delay_sec,
    -- HSL delay is negative when late, so the 5th percentile is the "p95 worst lateness"
    quantileState(0.05)(delay_sec)                    AS p95_late_delay_sec,
    sumState(toUInt64(has_critical_anomaly))          AS critical_anomalies,
    sumState(toUInt64(is_offline_replay))             AS offline_replays
FROM {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
GROUP BY bucket_1m, operator_id, transport_mode, route_short_name;

-- 5. Real-time hourly vehicle maintenance & safety summary (SimpleAggregateFunction)
CREATE TABLE IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.agg_vehicle_health_hourly
(
    bucket_1h             DateTime('UTC'),
    vehicle_id            String,
    operator_id           LowCardinality(String),
    transport_mode        LowCardinality(String),
    max_odometer_m        SimpleAggregateFunction(max, Nullable(Int64)),
    min_odometer_m        SimpleAggregateFunction(min, Nullable(Int64)),
    harsh_braking_count   SimpleAggregateFunction(sum, UInt64),
    door_moving_count     SimpleAggregateFunction(sum, UInt64),
    gps_degraded_count    SimpleAggregateFunction(sum, UInt64),
    total_events          SimpleAggregateFunction(sum, UInt64)
)
ENGINE = AggregatingMergeTree()
PARTITION BY toYYYYMM(bucket_1h)
ORDER BY (operator_id, vehicle_id, bucket_1h);

CREATE MATERIALIZED VIEW IF NOT EXISTS {{CLICKHOUSE_DATABASE}}.mv_vehicle_health_hourly
TO {{CLICKHOUSE_DATABASE}}.agg_vehicle_health_hourly
AS
SELECT
    toStartOfHour(event_ts)                                     AS bucket_1h,
    vehicle_id,
    operator_id,
    transport_mode,
    max(odometer_m)                                             AS max_odometer_m,
    min(odometer_m)                                             AS min_odometer_m,
    sum(toUInt64(has(anomaly_codes, 'HARSH_BRAKING')))          AS harsh_braking_count,
    sum(toUInt64(has(anomaly_codes, 'DOOR_OPEN_MOVING')))       AS door_moving_count,
    sum(toUInt64(has(anomaly_codes, 'GPS_DEGRADED')))           AS gps_degraded_count,
    count()                                                     AS total_events
FROM {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
GROUP BY bucket_1h, vehicle_id, operator_id, transport_mode;
