{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(event_date, route_key)',
        tags=['route'],
    )
}}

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
    sum(speed_kph)                          AS speed_kph_sum,
    count(speed_kph)                        AS speed_observations,
    sum(delay_sec)                          AS delay_sec_sum,
    count(delay_sec)                        AS delay_observations,

    quantile(0.05)(delay_sec)               AS p95_worst_delay_sec,
    quantile(0.01)(delay_sec)               AS p99_worst_delay_sec,
    quantile(0.03)(delay_sec)               AS p97_worst_delay_sec,
    quantile(0.95)(speed_kph)               AS p95_worst_speed_kph,
    quantile(0.99)(speed_kph)               AS p99_worst_speed_kph,
    quantile(0.97)(speed_kph)               AS p97_worst_speed_kph,
    100 * sum(is_late) / count()            AS late_pct,
    100 * sum(is_severely_late) / count()   AS severe_late_pct,
    100 * sum(has_critical_anomaly) / count() AS critical_an
    sum(is_late)                            AS late_events,
    sum(is_severely_late)                   AS severe_late_events,
    sum(has_critical_anomaly)               AS critical_anomaly_events
FROM events
GROUP BY event_date, route_key
