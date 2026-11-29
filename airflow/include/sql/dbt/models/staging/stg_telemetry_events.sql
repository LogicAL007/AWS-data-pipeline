-- Staging: one row per telemetry event. Cleaning only (dedup, empty string -> NULL, lag).
-- Business rules (SLA lateness, anomaly flags) live in the intermediate layer.
WITH source AS (
    -- FINAL collapses ReplacingMergeTree duplicates from at-least-once delivery
    SELECT * FROM {{ source('fleet_raw', 'raw_telemetry_events') }} FINAL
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
