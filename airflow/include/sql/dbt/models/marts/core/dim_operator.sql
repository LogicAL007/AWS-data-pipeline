{{
    config(
        materialized='incremental',
        incremental_strategy='delete+insert',
        unique_key='operator_key',
        order_by='(operator_key)',
    )
}}

-- Dimension (conformed): one row per operator (HSL operator code), type 1 (no history).
-- Incremental: re-merges only the operators active in the lookback window (see dim_vehicle).
WITH recent AS (
    SELECT
        operator_key,
        any(operator_id)        AS operator_id,
        min(event_date)         AS first_active_date,
        max(event_date)         AS last_active_date
    FROM {{ ref('int_vehicle_daily_activity') }}
    {{ lookback_filter('event_date', watermark='last_active_date') }}
    GROUP BY operator_key
),

combined AS (
    SELECT * FROM recent
    {% if is_incremental() %}
    UNION ALL
    SELECT operator_key, operator_id, first_active_date, last_active_date
    FROM {{ this }}
    WHERE operator_key IN (SELECT operator_key FROM recent)
    {% endif %}
)

SELECT
    operator_key,
    any(operator_id)        AS operator_id,
    min(first_active_date)  AS first_active_date,
    max(last_active_date)   AS last_active_date
FROM combined
GROUP BY operator_key
