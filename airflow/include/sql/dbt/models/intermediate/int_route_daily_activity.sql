{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(event_date, route_key)',
        tags=['route'],
    )
}}

-- Intermediate: one row per route (operator x mode x route_short_name) per UTC day, with natural
-- attributes and additive measures. Feeds dim_route and fct_route_daily. Incremental like
-- int_vehicle_daily_activity.
WITH events AS (
    SELECT * FROM {{ ref('int_telemetry_events_flagged') }}
    {{ lookback_filter('event_date') }}
)

SELECT
    event_date,
    any(date_key)                           AS date_key,
    route_key,
    any(operator_key)                       AS operator_key,
    any(operator_id)                        AS operator_id,
    any(transport_mode)                     AS transport_mode,
    any(route_short_name)                   AS route_short_name,
    count()                                 AS total_observations,
    uniqExact(vehicle_key)                  AS distinct_vehicles,
    -- sum + count pairs so averages can be re-aggregated correctly over any date range
    sum(speed_kph)                          AS speed_kph_sum,
    count(speed_kph)                        AS speed_observations,
    sum(delay_sec)                          AS delay_sec_sum,
    count(delay_sec)                        AS delay_observations,
    -- delay is negative when late, so the 5th percentile is the p95 worst lateness (not additive)
    quantile(0.05)(delay_sec)               AS p95_worst_delay_sec,
    sum(is_late)                            AS late_events,
    sum(is_severely_late)                   AS severe_late_events,
    sum(has_critical_anomaly)               AS critical_anomaly_events
FROM events
GROUP BY event_date, route_key
