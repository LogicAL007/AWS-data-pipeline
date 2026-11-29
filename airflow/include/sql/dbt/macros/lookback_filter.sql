{#-
  Incremental predicate shared by date-partitioned incremental models.
  Re-selects whole trailing days so `insert_overwrite` replaces complete `event_date` partitions
  (late / offline replays within `incremental_lookback_days` are absorbed on the next run).
-#}
{% macro lookback_filter(date_column='event_date') -%}
    {%- if is_incremental() -%}
    WHERE {{ date_column }} >= (SELECT max({{ date_column }}) FROM {{ this }}) - {{ var('incremental_lookback_days') }}
    {%- endif -%}
{%- endmacro %}
