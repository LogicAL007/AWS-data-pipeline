{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(date_key, route_key)',
    )
}}

-- Fact (periodic snapshot). Grain: one row per route per UTC day.
-- Foreign keys: dim_date, dim_route, dim_operator. Measures are additive sums and counts, except
-- distinct_vehicles and p95_worst_delay_sec, which are only valid at this grain.
SELECT
    date_key,
    route_key,
    operator_key,
    event_date,
    total_observations,
    distinct_vehicles,
    speed_kph_sum,
    speed_observations,
    delay_sec_sum,
    delay_observations,
    p95_worst_delay_sec,
    p99_worst_delay_sec,
    late_events,
    severe_late_events,
    critical_anomaly_events
FROM {{ ref('int_route_daily_activity') }}
{{ lookback_filter('event_date') }}
