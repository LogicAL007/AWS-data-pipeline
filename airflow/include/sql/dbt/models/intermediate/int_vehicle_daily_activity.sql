{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(event_date, vehicle_key)',
        tags=['vehicle'],
    )
}}

-- Intermediate: one row per vehicle per UTC day, with natural attributes and additive counters.
-- Feeds dim_vehicle, dim_operator and fct_vehicle_daily. Incrementally rebuilds the trailing
-- `incremental_lookback_days` day partitions; `dbt build --full-refresh` after a backfill.
WITH events AS (
    SELECT * FROM {{ ref('int_telemetry_events_flagged') }}
    {{ lookback_filter('event_date') }}
)

SELECT
    event_date,
    any(date_key)                           AS date_key,
    vehicle_key,
    any(operator_key)                       AS operator_key,
    any(vehicle_id)                         AS vehicle_id,
    any(operator_id)                        AS operator_id,
    argMax(transport_mode, event_ts)        AS transport_mode,
    argMax(route_short_name, event_ts)      AS last_route_short_name,
    min(event_ts)                           AS first_event_ts,
    max(event_ts)                           AS last_event_ts,
    min(odometer_m)                         AS min_odometer_m,
    max(odometer_m)                         AS max_odometer_m,
    count()                                 AS total_events,
    sum(is_late)                            AS late_events,
    sum(is_severely_late)                   AS severe_late_events,
    sum(is_harsh_braking)                   AS harsh_braking_events,
    sum(is_harsh_acceleration)              AS harsh_accel_events,
    sum(is_door_open_moving)                AS door_open_moving_events,
    sum(is_gps_degraded)                    AS gps_degraded_events,
    sum(is_offline_replay)                  AS offline_replay_events,
    sum(has_critical_anomaly)               AS critical_anomaly_events,
    sum(ingestion_lag_sec)                  AS ingestion_lag_sec_sum
FROM events
GROUP BY event_date, vehicle_key
