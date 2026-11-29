{{ config(order_by='(vehicle_key)') }}

-- Dimension (conformed): one row per operator-qualified vehicle, type 1: descriptive attributes
-- take the latest observed value. Measures live in the facts, not here.
WITH daily AS (
    SELECT * FROM {{ ref('int_vehicle_daily_activity') }}
)

SELECT
    vehicle_key,
    any(operator_key)                               AS operator_key,
    any(vehicle_id)                                 AS vehicle_id,
    any(operator_id)                                AS operator_id,
    argMax(transport_mode, last_event_ts)           AS transport_mode,
    argMax(last_route_short_name, last_event_ts)    AS latest_route,
    min(first_event_ts)                             AS first_seen_ts,
    max(last_event_ts)                              AS last_seen_ts
FROM daily
GROUP BY vehicle_key
