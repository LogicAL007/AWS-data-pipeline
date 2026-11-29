-- Drop one intermediate table or view (KIND placeholder = TABLE | VIEW)
DROP {{KIND}} IF EXISTS {{CLICKHOUSE_DATABASE}}.`{{TABLE}}`;
