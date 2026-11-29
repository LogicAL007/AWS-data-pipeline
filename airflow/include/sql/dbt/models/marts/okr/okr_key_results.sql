{{ config(order_by='(period_start, objective_id, key_result_id)') }}

-- OKR: progress of each key result, period to date. Grain: one row per key result per period
-- (seeds/okr_targets.csv). The actual is re-aggregated from kpi_fleet_daily's additive totals over
-- the period (a ratio of sums, not an average of daily ratios).
-- Status: ON_TRACK (target met), AT_RISK (attainment >= var `okr_at_risk_min_attainment_pct`),
-- OFF_TRACK, or NO_DATA (no telemetry in the period yet).
WITH targets AS (
    SELECT * FROM {{ ref('okr_targets') }}
),

period_totals AS (
    SELECT
        targets.key_result_id                   AS key_result_id,
        targets.period_start                    AS period_start,
        count()                                 AS days_measured,
        max(kpi.event_date)                     AS measured_through,
        sum(kpi.total_events)                   AS total_events,
        sum(kpi.late_events)                    AS late_events,
        sum(kpi.severe_late_events)             AS severe_late_events,
        sum(kpi.harsh_braking_events)           AS harsh_braking_events,
        sum(kpi.critical_anomaly_events)        AS critical_anomaly_events,
        sum(kpi.gps_degraded_events)            AS gps_degraded_events,
        sum(kpi.offline_replay_events)          AS offline_replay_events,
        sum(kpi.ingestion_lag_sec_sum)          AS ingestion_lag_sec_sum,
        avg(kpi.active_vehicles)                AS avg_active_vehicles
    FROM targets
    CROSS JOIN {{ ref('kpi_fleet_daily') }} AS kpi
    WHERE kpi.event_date BETWEEN targets.period_start AND targets.period_end
    GROUP BY targets.key_result_id, targets.period_start
),

actuals AS (
    SELECT
        targets.objective_id                                    AS objective_id,
        targets.objective                                       AS objective,
        targets.key_result_id                                   AS key_result_id,
        targets.key_result                                      AS key_result,
        targets.metric                                          AS metric,
        targets.direction                                       AS direction,
        targets.target_value                                    AS target_value,
        targets.period_start                                    AS period_start,
        targets.period_end                                      AS period_end,
        totals.days_measured                                    AS days_measured,
        if(totals.days_measured = 0, NULL, totals.measured_through) AS measured_through,
        -- each metric uses the same formula as its kpi_fleet_daily column
        round(multiIf(
            targets.metric = 'on_time_pct',
                100.0 * (1 - totals.late_events / nullIf(totals.total_events, 0)),
            targets.metric = 'severe_late_pct',
                100.0 * totals.severe_late_events / nullIf(totals.total_events, 0),
            targets.metric = 'harsh_braking_per_1k_events',
                1000.0 * totals.harsh_braking_events / nullIf(totals.total_events, 0),
            targets.metric = 'critical_anomalies_per_1k_events',
                1000.0 * totals.critical_anomaly_events / nullIf(totals.total_events, 0),
            targets.metric = 'gps_degraded_pct',
                100.0 * totals.gps_degraded_events / nullIf(totals.total_events, 0),
            targets.metric = 'offline_replay_pct',
                100.0 * totals.offline_replay_events / nullIf(totals.total_events, 0),
            targets.metric = 'avg_ingestion_lag_sec',
                totals.ingestion_lag_sec_sum / nullIf(totals.total_events, 0),
            targets.metric = 'active_vehicles',
                if(totals.days_measured = 0, NULL, totals.avg_active_vehicles),
            NULL
        ), 2)                                                   AS actual_value
    FROM targets
    LEFT JOIN period_totals AS totals
        ON targets.key_result_id = totals.key_result_id
        AND targets.period_start = totals.period_start
),

attainment AS (
    SELECT
        *,
        -- 100 = target met; below 100 = how close the actual is to the target
        round(least(100.0, multiIf(
            actual_value IS NULL, NULL,
            direction = 'higher_is_better' AND actual_value >= target_value, 100.0,
            direction = 'higher_is_better', 100.0 * actual_value / target_value,
            actual_value <= target_value, 100.0,
            100.0 * target_value / actual_value
        )), 1)                                                  AS attainment_pct
    FROM actuals
)

SELECT
    *,
    multiIf(
        attainment_pct IS NULL, 'NO_DATA',
        attainment_pct >= 100, 'ON_TRACK',
        attainment_pct >= {{ var('okr_at_risk_min_attainment_pct') }}, 'AT_RISK',
        'OFF_TRACK'
    )                                                           AS status
FROM attainment
