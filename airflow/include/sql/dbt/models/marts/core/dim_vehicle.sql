{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='vehicle_key',
        order_by='(vehicle_key)',
    )
}}

-- Dimension (conformed): one row per operator-qualified vehicle, type 1: descriptive attributes
-- take the latest observed value. Measures live in the facts, not here.
-- Incremental: each run aggregates only the vehicles seen in the lookback window, merges them with
-- their existing rows (first_seen keeps the full history) and replaces just those keys.
WITH recent AS (
    SELECT
        vehicle_key,
        any(operator_key)                               AS operator_key,
        any(vehicle_id)                                 AS vehicle_id,
        any(operator_id)                                AS operator_id,
        argMax(transport_mode, last_event_ts)           AS transport_mode,
        argMax(last_route_short_name, last_event_ts)    AS latest_route,
        min(first_event_ts)                             AS first_seen_ts,
        max(last_event_ts)                              AS last_seen_ts
    FROM {{ ref('int_vehicle_daily_activity') }}
    {{ lookback_filter('event_date', watermark='toDate(last_seen_ts)') }}
    GROUP BY vehicle_key
),

combined AS (
    SELECT *, last_seen_ts AS version_ts FROM recent
    {% if is_incremental() %}
    UNION ALL
    SELECT
        vehicle_key, operator_key, vehicle_id, operator_id, transport_mode, latest_route,
        first_seen_ts, last_seen_ts, last_seen_ts AS version_ts
    FROM {{ this }}
    WHERE vehicle_key IN (SELECT vehicle_key FROM recent)
    {% endif %}
)

SELECT
    vehicle_key,
    any(operator_key)                           AS operator_key,
    any(vehicle_id)                             AS vehicle_id,
    any(operator_id)                            AS operator_id,
    argMax(transport_mode, version_ts)          AS transport_mode,
    argMax(latest_route, version_ts)            AS latest_route,
    min(first_seen_ts)                          AS first_seen_ts,
    max(last_seen_ts)                           AS last_seen_ts
FROM combined
GROUP BY vehicle_key
