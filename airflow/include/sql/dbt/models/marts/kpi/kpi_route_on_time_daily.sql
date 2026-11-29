{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(event_date, operator_id, transport_mode, route_short_name)',
    )
}}

-- KPI (operations): daily route on-time performance against the 3-minute SLA (var
-- `late_threshold_sec`) and safety. Grain: one row per route per UTC day.
-- Incremental: only the trailing `incremental_lookback_days` day partitions are rebuilt.
WITH facts AS (
    SELECT * FROM {{ ref('fct_route_daily') }}
    {{ lookback_filter('event_date') }}
),

routes AS (
    SELECT * FROM {{ ref('dim_route') }}
)

SELECT
    facts.date_key                                                          AS date_key,
    facts.route_key                                                         AS route_key,
    facts.event_date                                                        AS event_date,
    routes.operator_id                                                      AS operator_id,
    routes.transport_mode                                                   AS transport_mode,
    routes.route_short_name                                                 AS route_short_name,
    facts.total_observations                                                AS total_observations,
    facts.distinct_vehicles                                                 AS distinct_vehicles,
    round(facts.speed_kph_sum / nullIf(facts.speed_observations, 0), 2)     AS avg_speed_kph,
    round(facts.delay_sec_sum / nullIf(facts.delay_observations, 0), 1)     AS avg_delay_sec,
    round(facts.p95_worst_delay_sec, 1)                                     AS p95_worst_delay_sec,
    round(facts.p99_worst_delay_sec, 1)                                     AS p99_worst_delay_sec,
    round(100.0 * (1 - facts.late_events / facts.total_observations), 2)    AS on_time_pct_3m_sla,
    facts.severe_late_events                                                AS severe_delay_events,
    facts.critical_anomaly_events                                           AS critical_safety_events
FROM facts
INNER JOIN routes ON facts.route_key = routes.route_key
