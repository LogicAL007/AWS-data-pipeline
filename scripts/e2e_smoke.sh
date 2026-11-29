#!/usr/bin/env bash
# End-to-end smoke test against the Docker Compose stack (`make up`):
#   bridge -> local API Gateway -> ingest Lambda -> Kinesis -> twin consumer -> DynamoDB
#                                              \-> Firehose emu -> S3 Bronze -> curator -> Silver
#   Airflow: fleet_lakehouse_ingest (S3 Silver -> ClickHouse) -> asset -> fleet_dbt_transform (marts)
#   Airflow runs dbt through Cosmos; Grafana: provisioned ClickHouse datasource + Fleet Command Center
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Same configuration as the stack (repo .env); no defaults here
[ -f "$ROOT/.env" ] || { echo "Missing $ROOT/.env: run 'make env'" >&2; exit 1; }
set -a; . "$ROOT/.env"; set +a

API="${INGEST_API_URL:?}"
CH="http://${CLICKHOUSE_USER:?}:${CLICKHOUSE_PASSWORD:?}@${CLICKHOUSE_HOST:?}:${CLICKHOUSE_PORT:?}"
DB="${CLICKHOUSE_DATABASE:?}"
BUCKET="${S3_LAKEHOUSE_BUCKET:?}"
TABLE="${DYNAMODB_TABLE_NAME:?}"
AWS_LOCAL=(aws --endpoint-url "${AWS_ENDPOINT_URL:?}" --region "${AWS_REGION:?}")
# LocalStack only: use the .env keys, never a real profile/session, against the local endpoint
export AWS_ACCESS_KEY_ID="${AWS_ACCESS_KEY_ID:?}" AWS_SECRET_ACCESS_KEY="${AWS_SECRET_ACCESS_KEY:?}"
unset AWS_PROFILE AWS_SESSION_TOKEN

ch() { curl -fsS "$CH/" --data-binary "$1"; }
GRAFANA="http://${GRAFANA_ADMIN_USER:?}:${GRAFANA_ADMIN_PASSWORD:?}@localhost:${GRAFANA_PORT:?}"
COMPOSE=(docker compose -f "$ROOT/docker/docker-compose.yml" -f "$ROOT/docker/compose.ops.yml" --env-file "$ROOT/.env")

echo "Waiting for ingest API..."
for _ in $(seq 1 60); do curl -fsS "$API/v1/health" >/dev/null 2>&1 && break; sleep 2; done
curl -fsS "$API/v1/health" >/dev/null

before=$(ch "SELECT count() FROM ${DB}.raw_telemetry_events")
INGEST_API_URL="$API" uv run fleet-bridge --source simulator --sink api --max-events 300

import_errors=$("${COMPOSE[@]}" exec -T airflow-scheduler airflow dags list-import-errors -o json 2>/dev/null || echo '[]')
[ "$import_errors" = "[]" ] || { echo "FAIL: Airflow DAG import errors: $import_errors"; exit 1; }

sla_obs() { ch "SELECT if((SELECT count() FROM system.tables WHERE database = '${DB}' AND name = 'kpi_route_on_time_daily') = 0, 0, (SELECT sum(total_observations) FROM ${DB}.kpi_route_on_time_daily))" 2>/dev/null || echo 0; }
sla_before=$(sla_obs)
echo "Waiting for Firehose + curator to land Silver Parquet in S3..."
for _ in $(seq 1 30); do
  silver_now=$("${AWS_LOCAL[@]}" s3 ls "s3://$BUCKET/silver/telemetry/" --recursive | wc -l | tr -d ' ')
  [ "$silver_now" -gt 0 ] && break
  sleep 2
done
echo "Triggering Airflow fleet_lakehouse_ingest DAG..."
"${COMPOSE[@]}" exec -T airflow-scheduler airflow dags trigger fleet_lakehouse_ingest >/dev/null
echo "Waiting for Airflow to load Silver into ClickHouse..."
for _ in $(seq 1 60); do
  after=$(ch "SELECT count() FROM ${DB}.raw_telemetry_events")
  [ "$after" -gt "$before" ] && break
  sleep 3
done
after=$(ch "SELECT count() FROM ${DB}.raw_telemetry_events")

echo "Waiting for the asset-triggered dbt DAG to rebuild the marts with the new events..."
for _ in $(seq 1 40); do
  [ "$(sla_obs)" -gt "$sla_before" ] && break
  sleep 5
done
sla_after=$(sla_obs)
twins=$("${AWS_LOCAL[@]}" dynamodb scan --table-name "$TABLE" --select COUNT --query Count --output text)
silver=$("${AWS_LOCAL[@]}" s3 ls "s3://$BUCKET/silver/telemetry/" --recursive | wc -l | tr -d ' ')
mv_rows=$(ch "SELECT countMerge(event_count) FROM ${DB}.agg_fleet_1m")
grafana_ch=$(curl -fsS "$GRAFANA/api/datasources/uid/clickhouse/health" | grep -c '"status":"OK"' || true)
dbt_docs_ok=0
for _ in $(seq 1 30); do
  if curl -fsS "http://localhost:${DBT_DOCS_PORT:?}/" -o /tmp/dbt_docs_smoke.html && grep -qi "dbt" /tmp/dbt_docs_smoke.html; then
    dbt_docs_ok=1
    rm -f /tmp/dbt_docs_smoke.html
    break
  fi
  sleep 3
done
dashboard=0
for uid in fleet-platform-sre fleet-command-center fleet-kpis fleet-okrs; do
  if curl -fsS "$GRAFANA/api/dashboards/uid/$uid" | grep -q "\"uid\":\"$uid\""; then dashboard=$((dashboard + 1)); fi
done

echo "ClickHouse rows: $before -> $after | MV events: $mv_rows | route KPI observations: $sla_before -> $sla_after | DynamoDB items: $twins | Silver files: $silver"
echo "Grafana ClickHouse datasource ok: $grafana_ch | dashboards provisioned: $dashboard/4 | dbt Docs ok: $dbt_docs_ok"
[ "$after" -gt "$before" ] || { echo "FAIL: no new rows reached ClickHouse"; exit 1; }
[ "$twins" -gt 0 ] || { echo "FAIL: no device twins in DynamoDB"; exit 1; }
[ "$silver" -gt 0 ] || { echo "FAIL: no Silver Parquet in S3"; exit 1; }
[ "$mv_rows" -gt 0 ] || { echo "FAIL: materialized view empty"; exit 1; }
[ "$sla_after" -gt "$sla_before" ] || { echo "FAIL: Airflow/dbt did not rebuild the marts"; exit 1; }
[ "$grafana_ch" = "1" ] || { echo "FAIL: Grafana ClickHouse datasource unhealthy"; exit 1; }
[ "$dashboard" -eq 4 ] || { echo "FAIL: Grafana dashboards not provisioned ($dashboard/4)"; exit 1; }
[ "$dbt_docs_ok" -ge 1 ] || { echo "FAIL: dbt Docs site not reachable"; exit 1; }
echo "E2E smoke test passed"
