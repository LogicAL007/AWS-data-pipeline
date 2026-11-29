{{ config(order_by='(operator_key)') }}

-- Dimension (conformed): one row per operator (HSL operator code), type 1 (no history).
WITH daily AS (
    SELECT * FROM {{ ref('int_vehicle_daily_activity') }}
)

SELECT
    operator_key,
    any(operator_id)        AS operator_id,
    min(event_date)         AS first_active_date,
    max(event_date)         AS last_active_date
FROM daily
GROUP BY operator_key
