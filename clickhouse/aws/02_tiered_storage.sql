ALTER TABLE {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
    MODIFY SETTING storage_policy = 's3_tiered';

ALTER TABLE {{CLICKHOUSE_DATABASE}}.raw_telemetry_events
    MODIFY TTL toDateTime(event_ts) + INTERVAL 14 DAY TO VOLUME 's3_cold',
               toDateTime(event_ts) + INTERVAL 365 DAY DELETE;
