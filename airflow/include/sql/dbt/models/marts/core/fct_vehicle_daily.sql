{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(date_key, vehicle_key)',
    )
}}

-- Fact (periodic snapshot). Grain: one row per vehicle per UTC day.
-- Foreign keys: dim_date, dim_vehicle, dim_operator. Every measure is additive.
SELECT
    date_key,
    vehicle_key,
    operator_key,
    event_date,
    first_event_ts,
    last_event_ts,
    min_odometer_m,
    max_odometer_m,
    total_events,
    late_events,
    severe_late_events,
    harsh_braking_events,
    harsh_accel_events,
    door_open_moving_events,
    gps_degraded_events,
    offline_replay_events,
    critical_anomaly_events,
    ingestion_lag_sec_sum
FROM {{ ref('int_vehicle_daily_activity') }}
{{ lookback_filter('event_date') }}
