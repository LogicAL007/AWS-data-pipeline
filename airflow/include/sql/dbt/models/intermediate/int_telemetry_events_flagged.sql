-- Intermediate: event grain + reusable business flags (SLA lateness, anomaly indicators) and the
-- conformed Kimball keys. Every dimension and fact derives keys and flags from here, so they exist once.
WITH events AS (
    SELECT * FROM {{ ref('stg_telemetry_events') }}
)

SELECT
    event_id,
    toDate(event_ts)                                                         AS event_date,
    toYYYYMMDD(toDate(event_ts))                                             AS date_key,
    {{ surrogate_key(['operator_id']) }}                                     AS operator_key,
    {{ surrogate_key(['operator_id', 'vehicle_id']) }}                       AS vehicle_key,
    {{ surrogate_key(['operator_id', 'transport_mode', "coalesce(route_short_name, 'UNASSIGNED')"]) }} AS route_key,
    event_ts,
    operator_id,
    vehicle_id,
    transport_mode,
    coalesce(route_short_name, 'UNASSIGNED')                                 AS route_short_name,
    speed_kph,
    delay_sec,
    odometer_m,
    ingestion_lag_sec,
    is_offline_replay,
    has_critical_anomaly,
    -- Unknown delay is never counted as late
    toUInt8(coalesce(delay_sec, 0) <= {{ var('late_threshold_sec') }})        AS is_late,
    toUInt8(coalesce(delay_sec, 0) <= {{ var('severe_late_threshold_sec') }}) AS is_severely_late,
    toUInt8(has(anomaly_codes, 'HARSH_BRAKING'))                             AS is_harsh_braking,
    toUInt8(has(anomaly_codes, 'HARSH_ACCELERATION'))                        AS is_harsh_acceleration,
    toUInt8(has(anomaly_codes, 'DOOR_OPEN_MOVING'))                          AS is_door_open_moving,
    toUInt8(has(anomaly_codes, 'GPS_DEGRADED'))                              AS is_gps_degraded
FROM events
