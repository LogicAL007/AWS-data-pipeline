{{ config(order_by='(period_start, objective_id)') }}

-- OKR: progress of each objective, rolled up from its key results. Grain: one row per objective
-- per period. An objective is as healthy as its worst key result.
WITH rollup AS (
    SELECT
        objective_id,
        period_start,
        any(objective)                      AS objective,
        any(period_end)                     AS period_end,
        count()                             AS key_results,
        countIf(status = 'ON_TRACK')        AS on_track,
        countIf(status = 'AT_RISK')         AS at_risk,
        countIf(status = 'OFF_TRACK')       AS off_track,
        countIf(status = 'NO_DATA')         AS no_data,
        round(avg(attainment_pct), 1)       AS avg_attainment_pct
    FROM {{ ref('okr_key_results') }}
    GROUP BY objective_id, period_start
)

SELECT
    *,
    multiIf(
        off_track > 0, 'OFF_TRACK',
        at_risk > 0, 'AT_RISK',
        no_data = key_results, 'NO_DATA',
        'ON_TRACK'
    ) AS status
FROM rollup
