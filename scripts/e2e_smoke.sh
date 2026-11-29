#!/usr/bin/env bash
# End-to-end smoke test against the Docker Compose stack (`make up`):
#   bridge -> local API Gateway -> ingest Lambda -> Kinesis -> twin consumer -> DynamoDB
#                                              \-> Firehose emu -> S3 Bronze -> curator -> Silver
#   Airflow: fleet_lakehouse_ingest (S3 Silver -> ClickHouse) -> asset -> fleet_dbt_transform (marts)
#   Airflow runs dbt through Cosmos; Grafana: provisioned ClickHouse datasource + 4 dashboards; dbt Docs site
#
# Every hop is asynchronous, so each one is a bounded wait for *new* output (counts taken before the
# burst). A hop that times out fails with its name, the pipeline state and the logs of the services on
# that hop, never silently.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Same configuration as the stack (repo .env); no defaults here
[ -f "$ROOT/.env" ] || { echo "Missing $ROOT/.env: run 'make env'" >&2; exit 1; }
set -a; . "$ROOT/.env"; set +a

API="${INGEST_API_URL:?}"
CH="http://${CLICKHOUSE_USER:?}:${CLICKHOUSE_PASSWORD:?}@${CLICKHOUSE_HOST:?}:${CLICKHOUSE_PORT:?}"
DB="${CLICKHOUSE_DATABASE:?}"
BUCKET="${S3_LAKEHOUSE_BUCKET:?}"
TABLE="${DYNAMODB_TABLE_NAME:?}"
DBT_DOCS="http://localhost:${DBT_DOCS_PORT:?}"
GRAFANA="http://${GRAFANA_ADMIN_USER:?}:${GRAFANA_ADMIN_PASSWORD:?}@localhost:${GRAFANA_PORT:?}"
DASHBOARDS=(fleet-platform-sre fleet-command-center fleet-kpis fleet-okrs)
AWS_LOCAL=(aws --endpoint-url "${AWS_ENDPOINT_URL:?}" --region "${AWS_REGION:?}")
# LocalStack only: use the .env keys, never a real profile/session, against the local endpoint
export AWS_ACCESS_KEY_ID="${AWS_ACCESS_KEY_ID:?}" AWS_SECRET_ACCESS_KEY="${AWS_SECRET_ACCESS_KEY:?}"
unset AWS_PROFILE AWS_SESSION_TOKEN
COMPOSE=(docker compose -f "$ROOT/docker/docker-compose.yml" -f "$ROOT/docker/compose.ops.yml" --env-file "$ROOT/.env")

# Any other unexpected failure still says where it happened
trap 'echo "FAIL: unexpected error at line $LINENO: $BASH_COMMAND" >&2' ERR

# ---------------------------------------------------------------- probes (never fail: 0 / empty = not yet)
ch() { curl -fsS "$CH/" --data-binary "$1"; }
ch_rows() { ch "SELECT count() FROM ${DB}.raw_telemetry_events" 2>/dev/null || echo 0; }
# `aws s3 ls` exits 1 when a prefix is still empty: that means 0 objects, not an error
s3_count() { { "${AWS_LOCAL[@]}" s3 ls "s3://$BUCKET/$1" --recursive 2>/dev/null || true; } | wc -l | tr -d ' '; }
route_kpi_obs() {
  ch "SELECT if((SELECT count() FROM system.tables WHERE database = '${DB}' AND name = 'kpi_route_on_time_daily') = 0, 0,
      (SELECT sum(total_observations) FROM ${DB}.kpi_route_on_time_daily))" 2>/dev/null || echo 0
}

# ---------------------------------------------------------------- waits and failures
# wait_until <timeout_sec> <interval_sec> <what> <command...>: re-run the command until it succeeds
wait_until() {
  local timeout=$1 interval=$2 what=$3 start=$SECONDS
  shift 3
  echo "Waiting for $what (up to ${timeout}s)..."
  until "$@" 2>/dev/null; do
    (( SECONDS - start < timeout )) || return 1
    sleep "$interval"
  done
  echo "  ok after $((SECONDS - start))s"
}

# fail <message> [compose services whose logs explain the failing hop...]
fail() {
  local msg=$1 svc
  shift
  trap - ERR
  echo "FAIL: $msg" >&2
  echo "--- pipeline state (before burst -> now)" >&2
  echo "  Bronze objects: ${bronze_before:-?} -> $(s3_count bronze/) | Silver files: ${silver_before:-?} -> $(s3_count silver/telemetry/)" >&2
  echo "  ClickHouse rows: ${rows_before:-?} -> $(ch_rows) | route KPI observations: ${kpi_before:-?} -> $(route_kpi_obs)" >&2
  for svc in "$@"; do
    echo "--- last 25 log lines: $svc" >&2
    "${COMPOSE[@]}" logs --tail 25 --no-log-prefix "$svc" 2>&1 | cut -c1-300 >&2 || true
  done
  exit 1
}

# ---------------------------------------------------------------- 1. ingest API
api_up() { curl -fsS "$API/v1/health" -o /dev/null; }
wait_until 120 2 "the ingest API" api_up || fail "ingest API not healthy at $API/v1/health" ingest-api

import_errors=$("${COMPOSE[@]}" exec -T airflow-scheduler airflow dags list-import-errors -o json 2>/dev/null || echo '[]')
[ "$import_errors" = "[]" ] || fail "Airflow DAG import errors: $import_errors"

# ---------------------------------------------------------------- 2. burst of simulated events
bronze_before=$(s3_count bronze/)
silver_before=$(s3_count silver/telemetry/)
rows_before=$(ch_rows)
kpi_before=$(route_kpi_obs)
INGEST_API_URL="$API" uv run fleet-bridge --source simulator --sink api --max-events 300 \
  || fail "the bridge could not send the burst to the ingest API" ingest-api

# ---------------------------------------------------------------- 3. streaming hops (stream-worker)
new_bronze() { [ "$(s3_count bronze/)" -gt "$bronze_before" ]; }
wait_until 90 3 "Kinesis -> Firehose emulator -> new Bronze objects in S3" new_bronze \
  || fail "no new Bronze objects: the stream worker is not consuming Kinesis" stream-worker ingest-api localstack

new_silver() { [ "$(s3_count silver/telemetry/)" -gt "$silver_before" ]; }
wait_until 60 3 "the curator to write new Silver Parquet" new_silver \
  || fail "Bronze arrived but no new Silver Parquet: the curator failed" stream-worker

# ---------------------------------------------------------------- 4. Airflow: S3 -> ClickHouse -> dbt
echo "Triggering Airflow fleet_lakehouse_ingest DAG..."
"${COMPOSE[@]}" exec -T airflow-scheduler airflow dags trigger fleet_lakehouse_ingest >/dev/null \
  || fail "could not trigger fleet_lakehouse_ingest" airflow-scheduler

new_rows() { [ "$(ch_rows)" -gt "$rows_before" ]; }
wait_until 180 5 "fleet_lakehouse_ingest to load the new Silver files into ClickHouse" new_rows \
  || fail "Silver is in S3 but no new rows in ClickHouse: check the fleet_lakehouse_ingest run" airflow-scheduler clickhouse

marts_rebuilt() { [ "$(route_kpi_obs)" -gt "$kpi_before" ]; }
wait_until 300 10 "the asset-triggered fleet_dbt_transform to rebuild the KPI marts" marts_rebuilt \
  || fail "new rows in ClickHouse but kpi_route_on_time_daily did not grow: check the fleet_dbt_transform run" airflow-scheduler

# ---------------------------------------------------------------- 5. side outputs and serving
twins=$("${AWS_LOCAL[@]}" dynamodb scan --table-name "$TABLE" --select COUNT --query Count --output text 2>/dev/null || echo 0)
[ "$twins" -gt 0 ] || fail "no device twins in DynamoDB" stream-worker
mv_rows=$(ch "SELECT countMerge(event_count) FROM ${DB}.agg_fleet_1m" 2>/dev/null || echo 0)
[ "$mv_rows" -gt 0 ] || fail "materialized view agg_fleet_1m is empty" clickhouse

grafana_ok() { curl -fsS "$GRAFANA/api/datasources/uid/clickhouse/health" | grep -q '"status":"OK"'; }
grafana_ok || fail "Grafana ClickHouse datasource unhealthy" grafana
dashboards=0
for uid in "${DASHBOARDS[@]}"; do
  if curl -fsS "$GRAFANA/api/dashboards/uid/$uid" 2>/dev/null | grep -q "\"uid\":\"$uid\""; then
    dashboards=$((dashboards + 1))
  else
    echo "  missing Grafana dashboard: $uid" >&2
  fi
done
[ "$dashboards" -eq "${#DASHBOARDS[@]}" ] || fail "Grafana dashboards provisioned: $dashboards/${#DASHBOARDS[@]}" grafana

dbt_docs_up() { curl -fsS "$DBT_DOCS/" | grep -qi "dbt"; }
wait_until 90 3 "the dbt Docs site" dbt_docs_up || fail "dbt Docs site not reachable at $DBT_DOCS" dbt-docs

echo "Bronze objects: $bronze_before -> $(s3_count bronze/) | Silver files: $silver_before -> $(s3_count silver/telemetry/)"
echo "ClickHouse rows: $rows_before -> $(ch_rows) | MV events: $mv_rows | route KPI observations: $kpi_before -> $(route_kpi_obs)"
echo "DynamoDB twins: $twins | Grafana datasource ok, dashboards: $dashboards/${#DASHBOARDS[@]} | dbt Docs ok"
echo "E2E smoke test passed"
