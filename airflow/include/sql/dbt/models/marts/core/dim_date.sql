{{ config(order_by='(date_key)') }}

-- Dimension (conformed): one row per calendar day from var `date_spine_start` to the end of next
-- year. Generated, not derived from events, so days without telemetry still exist.
WITH spine AS (
    SELECT toDate('{{ var("date_spine_start") }}') + number AS date_day
    FROM numbers(toUInt64(dateDiff('day', toDate('{{ var("date_spine_start") }}'), addYears(toStartOfYear(today()), 2))))
)

SELECT
    toYYYYMMDD(date_day)                                            AS date_key,
    date_day,
    toYear(date_day)                                                AS year,
    toQuarter(date_day)                                             AS quarter,
    concat(toString(toYear(date_day)), '-Q', toString(toQuarter(date_day))) AS year_quarter,
    toMonth(date_day)                                               AS month,
    monthName(date_day)                                             AS month_name,
    toISOWeek(date_day)                                             AS iso_week,
    toDayOfMonth(date_day)                                          AS day_of_month,
    toDayOfWeek(date_day)                                           AS day_of_week,
    dateName('weekday', date_day)                                   AS day_name,
    toUInt8(toDayOfWeek(date_day) >= 6)                             AS is_weekend
FROM spine
