-- Staging: one row per telemetry event. Cleaning only (empty string -> NULL, ingestion lag).
-- Business rules (SLA lateness, anomaly flags) live in the intermediate layer.
-- No FINAL: the ingest load (fleet_ingester/02_load.sql) deduplicates on write, so the raw table
-- already holds one row per event_id and incremental models can prune by event date cheaply.
-- The direct push loader (zero-Docker mode, CI seed) dedupes on write the same way;
-- ReplacingMergeTree stays as a safety net.
WITH source AS (
    SELECT * FROM {{ source('fleet_raw', 'raw_telemetry_events') }}
)

SELECT
    event_id,
    event_type,
    transport_mode,
    operator_id,
    vehicle_id,
    nullIf(route_id, '')                        AS route_id,
    nullIf(route_short_name, '')                AS route_short_name,
    nullIf(direction_id, '')                    AS direction_id,
    nullIf(headsign, '')                        AS headsign,
    event_ts,
    ingested_ts,
    dateDiff('second', event_ts, ingested_ts)   AS ingestion_lag_sec,
    latitude,
    longitude,
    speed_mps,
    speed_kph,
    acceleration_mps2,
    heading_deg,
    odometer_m,
    delay_sec,
    door_open,
    location_source,
    occupancy_level,
    is_offline_replay,
    anomaly_codes,
    has_critical_anomaly
FROM source
