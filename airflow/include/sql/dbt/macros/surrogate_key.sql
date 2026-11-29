{#-
  Kimball surrogate key: a deterministic UInt64 hash of the natural key columns.
  Every dimension and fact builds its keys with this macro, so the keys conform across the star.
  The CAST drops LowCardinality (hashing a LowCardinality column returns LowCardinality(UInt64)).
-#}
{% macro surrogate_key(columns) -%}
    CAST(cityHash64({{ columns | join(', ') }}) AS UInt64)
{%- endmacro %}
