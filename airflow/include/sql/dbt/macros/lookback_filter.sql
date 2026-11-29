{#-
  Incremental predicate shared by the incremental models.
  Re-selects whole trailing days so late / offline replays within `incremental_lookback_days` are
  absorbed on the next run: `insert_overwrite` models replace complete `event_date` partitions, and
  `delete+insert` dimensions re-merge every key seen in the window.
  `watermark` is the expression read from the existing table when it has no `date_column`
  (dimensions keep `last_active_date` / `last_seen_ts` instead of `event_date`).
-#}
{% macro lookback_filter(date_column='event_date', watermark=none) -%}
    {%- if is_incremental() -%}
    WHERE {{ date_column }} >= (SELECT max({{ watermark or date_column }}) FROM {{ this }}) - {{ var('incremental_lookback_days') }}
    {%- endif -%}
{%- endmacro %}
