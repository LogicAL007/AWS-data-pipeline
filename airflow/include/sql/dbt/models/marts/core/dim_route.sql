{{ config(order_by='(route_key)') }}

-- Dimension (conformed): one row per route (operator x transport mode x route_short_name).
-- Events without a route are kept under route_short_name 'UNASSIGNED'.
WITH daily AS (
    SELECT * FROM {{ ref('int_route_daily_activity') }}
)

SELECT
    route_key,
    any(operator_key)       AS operator_key,
    any(operator_id)        AS operator_id,
    any(transport_mode)     AS transport_mode,
    any(route_short_name)   AS route_short_name,
    min(event_date)         AS first_active_date,
    max(event_date)         AS last_active_date
FROM daily
GROUP BY route_key
