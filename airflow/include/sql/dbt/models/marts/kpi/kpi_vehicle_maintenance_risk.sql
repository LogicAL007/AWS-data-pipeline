{{ config(order_by='(risk_tier, maintenance_risk_score, vehicle_key)') }}

{%- set risk = var('maintenance_risk') %}

-- KPI (maintenance): vehicle-level predictive maintenance and safety risk score over the whole
-- observed history. Grain: one row per vehicle. Weights and tier cut-offs: var `maintenance_risk`.
WITH vehicle_totals AS (
    SELECT
        vehicle_key,
        max(max_odometer_m)                                         AS latest_odometer_m,
        coalesce(max(max_odometer_m) - min(min_odometer_m), 0)      AS observed_distance_m,
        sum(total_events)                                           AS total_events,
        sum(harsh_braking_events)                                   AS harsh_braking_events,
        sum(harsh_accel_events)                                     AS harsh_accel_events,
        sum(door_open_moving_events)                                AS door_open_moving_events,
        sum(gps_degraded_events)                                    AS gps_degraded_events,
        sum(offline_replay_events)                                  AS offline_replay_events
    FROM {{ ref('fct_vehicle_daily') }}
    GROUP BY vehicle_key
),

scored AS (
    SELECT
        vehicles.vehicle_key                AS vehicle_key,
        vehicles.vehicle_id                 AS vehicle_id,
        vehicles.operator_id                AS operator_id,
        vehicles.transport_mode             AS transport_mode,
        vehicles.last_seen_ts               AS last_seen_ts,
        totals.latest_odometer_m            AS latest_odometer_m,
        totals.observed_distance_m          AS observed_distance_m,
        totals.total_events                 AS total_events,
        totals.harsh_braking_events         AS harsh_braking_events,
        totals.harsh_accel_events           AS harsh_accel_events,
        totals.door_open_moving_events      AS door_open_moving_events,
        totals.gps_degraded_events          AS gps_degraded_events,
        totals.offline_replay_events        AS offline_replay_events,
        round(
            toFloat64(least(
                {{ risk.max_score }},
                totals.harsh_braking_events * {{ risk.harsh_braking_points }}
                + totals.door_open_moving_events * {{ risk.door_open_moving_points }}
                + totals.harsh_accel_events * {{ risk.harsh_accel_points }}
                + totals.gps_degraded_events * {{ risk.gps_degraded_points }}
                + totals.offline_replay_events * {{ risk.offline_replay_points }}
                + if(coalesce(totals.latest_odometer_m, 0) > {{ risk.high_mileage_threshold_m }}, {{ risk.high_mileage_points }}, 0)
            )),
            1
        )                                   AS maintenance_risk_score
    FROM vehicle_totals AS totals
    INNER JOIN {{ ref('dim_vehicle') }} AS vehicles ON totals.vehicle_key = vehicles.vehicle_key
)

SELECT
    *,
    multiIf(
        maintenance_risk_score >= {{ risk.tier_high_min_score }}, 'HIGH',
        maintenance_risk_score >= {{ risk.tier_medium_min_score }}, 'MEDIUM',
        'LOW'
    ) AS risk_tier
FROM scored
