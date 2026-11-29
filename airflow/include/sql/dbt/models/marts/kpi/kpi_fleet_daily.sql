{{
    config(
        materialized='incremental',
        incremental_strategy='insert_overwrite',
        partition_by='event_date',
        order_by='(date_key)',
    )
}}

-- KPI (fleet): fleet-wide daily service, safety and data-freshness KPIs. Grain: one row per UTC day.
-- The additive totals are kept beside each ratio so okr_key_results can re-aggregate any period.
WITH facts AS (
    SELECT * FROM {{ ref('fct_vehicle_daily') }}
    {{ lookback_filter('event_date') }}
),

daily AS (
    SELECT
        date_key,
        any(event_date)                 AS event_date,
        uniqExact(vehicle_key)          AS active_vehicles,
        uniqExact(operator_key)         AS active_operators,
        sum(total_events)               AS total_events,
        sum(late_events)                AS late_events,
        sum(severe_late_events)         AS severe_late_events,
        sum(harsh_braking_events)       AS harsh_braking_events,
        sum(critical_anomaly_events)    AS critical_anomaly_events,
        sum(gps_degraded_events)        AS gps_degraded_events,
        sum(offline_replay_events)      AS offline_replay_events,
        sum(ingestion_lag_sec_sum)      AS ingestion_lag_sec_sum
    FROM facts
    GROUP BY date_key
)

SELECT
    daily.date_key                                                          AS date_key,
    daily.event_date                                                        AS event_date,
    dates.year_quarter                                                      AS year_quarter,
    dates.day_name                                                          AS day_name,
    dates.is_weekend                                                        AS is_weekend,
    daily.active_vehicles                                                   AS active_vehicles,
    daily.active_operators                                                  AS active_operators,
    daily.total_events                                                      AS total_events,
    daily.late_events                                                       AS late_events,
    daily.severe_late_events                                                AS severe_late_events,
    daily.harsh_braking_events                                              AS harsh_braking_events,
    daily.critical_anomaly_events                                           AS critical_anomaly_events,
    daily.gps_degraded_events                                               AS gps_degraded_events,
    daily.offline_replay_events                                             AS offline_replay_events,
    daily.ingestion_lag_sec_sum                                             AS ingestion_lag_sec_sum,
    round(100.0 * (1 - daily.late_events / daily.total_events), 2)          AS on_time_pct,
    round(100.0 * daily.severe_late_events / daily.total_events, 2)         AS severe_late_pct,
    round(1000.0 * daily.harsh_braking_events / daily.total_events, 2)      AS harsh_braking_per_1k_events,
    round(1000.0 * daily.critical_anomaly_events / daily.total_events, 2)   AS critical_anomalies_per_1k_events,
    round(100.0 * daily.gps_degraded_events / daily.total_events, 2)        AS gps_degraded_pct,
    round(100.0 * daily.offline_replay_events / daily.total_events, 2)      AS offline_replay_pct,
    round(daily.ingestion_lag_sec_sum / daily.total_events, 1)              AS avg_ingestion_lag_sec
FROM daily
INNER JOIN {{ ref('dim_date') }} AS dates ON daily.date_key = dates.date_key
