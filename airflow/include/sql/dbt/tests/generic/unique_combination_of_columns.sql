{#- Fails for each combination of `combination_of_columns` that appears more than once (model grain check). -#}
{% test unique_combination_of_columns(model, combination_of_columns) %}

SELECT
    {{ combination_of_columns | join(', ') }},
    count() AS occurrences
FROM {{ model }}
GROUP BY {{ combination_of_columns | join(', ') }}
HAVING occurrences > 1

{% endtest %}
