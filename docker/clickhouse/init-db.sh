#!/usr/bin/env bash
# Render {{CLICKHOUSE_DATABASE}} from $CLICKHOUSE_DB and apply the ClickHouse DDL.
set -euo pipefail

DB="${CLICKHOUSE_DB:?CLICKHOUSE_DB must be set}"
sed "s/{{CLICKHOUSE_DATABASE}}/${DB}/g" /opt/fleet/sql/01_schema.sql \
  | clickhouse-client --multiquery
