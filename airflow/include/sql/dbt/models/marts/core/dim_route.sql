{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='route_key',
        order_by='(route_key)',
    )
}}

-- Dimension (conformed): one row per route (operator x transport mode x route_short_name).
-- Events without a route are kept under route_short_name 'UNASSIGNED'.
-- Incremental: re-merges only the routes active in the lookback window (see dim_vehicle).
WITH recent AS (
    SELECT
        route_key,
        any(operator_key)       AS operator_key,
        any(operator_id)        AS operator_id,
        any(transport_mode)     AS transport_mode,
        any(route_short_name)   AS route_short_name,
        min(event_date)         AS first_active_date,
        max(event_date)         AS last_active_date
    FROM {{ ref('int_route_daily_activity') }}
    {{ lookback_filter('event_date', watermark='last_active_date') }}
    GROUP BY route_key
),

combined AS (
    SELECT * FROM recent
    {% if is_incremental() %}
    UNION ALL
    SELECT
        route_key, operator_key, operator_id, transport_mode, route_short_name,
        first_active_date, last_active_date
    FROM {{ this }}
    WHERE route_key IN (SELECT route_key FROM recent)
    {% endif %}
)

SELECT
    route_key,
    any(operator_key)       AS operator_key,
    any(operator_id)        AS operator_id,
    any(transport_mode)     AS transport_mode,
    any(route_short_name)   AS route_short_name,
    min(first_active_date)  AS first_active_date,
    max(last_active_date)   AS last_active_date
FROM combined
GROUP BY route_key
