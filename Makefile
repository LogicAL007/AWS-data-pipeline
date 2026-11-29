.PHONY: help env setup lint typecheck test test-integration check live-burst sim-burst urls \
        airflow-dags airflow-test airflow-trigger up down logs e2e stack-burst stack-live-burst ch-migrate dbt-build dbt-docs \
        lambda-bundle ops-bundle tf-fmt tf-validate tf-plan clean

# Repo-root .env is the single source of configuration for docker compose, dbt and the stack
# scripts (none of them have defaults). Python code reads it itself; unit tests never do.
# Every compose target depends on the `.env` rule below, so the file always exists here.
COMPOSE  := docker compose -f docker/docker-compose.yml -f docker/compose.ops.yml --env-file .env
AIRFLOW  := $(COMPOSE) exec -T airflow-scheduler airflow
LOAD_ENV := set -a; [ ! -f .env ] || . ./.env; set +a;
DBT     := uvx --from 'dbt-core~=1.12.0' --with 'dbt-clickhouse~=1.10.0' dbt
DBT_DIR  := airflow/include/sql/dbt
DBT_ARGS := --project-dir $(DBT_DIR) --profiles-dir $(DBT_DIR)
TF_DIR  := infra/terraform
ENV     ?= dev

help: ## List targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-18s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- Python quality
env: ## Create .env from .env.example (never overwrites an existing .env)
	@if [ -f .env ]; then echo ".env already exists (compare with .env.example)"; else cp .env.example .env && echo "Created .env"; fi
	@if [ -f airflow/.env ]; then echo "airflow/.env already exists"; else cp airflow/.env.example airflow/.env && echo "Created airflow/.env"; fi

# docker compose, dbt and the stack scripts have no defaults: create .env on first use
.env: airflow/.env
	@test -f .env || { cp .env.example .env && echo "Created .env from .env.example"; }

airflow/.env:
	cp airflow/.env.example airflow/.env
	@echo "Created airflow/.env from airflow/.env.example"

setup: ## Install all dependencies (core + platform + dev)
	uv sync --all-extras

lint: ## Ruff lint
	uv run ruff check src tests airflow

typecheck: ## Strict mypy
	uv run mypy src tests

test: ## Unit + moto AWS integration tests (no Docker needed)
	uv run pytest -v -m "not clickhouse" --cov=fleet_telemetry

test-integration: .env ## ClickHouse + LocalStack tests against `make up` (TRUNCATES the stack's ClickHouse tables)
	$(LOAD_ENV) LOCALSTACK_URL="$$AWS_ENDPOINT_URL" REQUIRE_CLICKHOUSE=1 uv run pytest -v -m clickhouse

check: lint typecheck test ## lint + typecheck + test

# ---------------------------------------------------------------- Zero-Docker local pipeline
live-burst: ## Stream live Helsinki vehicles into the local lakehouse (+ ClickHouse if up)
	uv run fleet-bridge --source hsl-live --sink local-lakehouse --max-events 250 --duration-sec 15

sim-burst: ## Offline simulator (duplicates, offline replays, corrupt sensors) into the local lakehouse
	uv run fleet-bridge --source simulator --sink local-lakehouse --max-events 300

urls: .env ## Print the local stack URLs and logins
	@$(LOAD_ENV) echo "Grafana    http://localhost:$$GRAFANA_PORT   ($$GRAFANA_ADMIN_USER / $$GRAFANA_ADMIN_PASSWORD)"; \
	echo "Airflow    http://localhost:$$AIRFLOW_PORT   ($$AIRFLOW_ADMIN_USER / $$AIRFLOW_ADMIN_PASSWORD)"; \
	echo "dbt Docs   http://localhost:$$DBT_DOCS_PORT"; \
	echo "API        $$INGEST_API_URL/v1/health"; \
	echo "ClickHouse http://localhost:$$CLICKHOUSE_PORT/play"

# ---------------------------------------------------------------- Full stack (LocalStack)
up: .env ## Start LocalStack, ClickHouse, ingest API, stream worker, Airflow and Grafana (waits until healthy)
	$(COMPOSE) up -d --build --wait --wait-timeout 600
	@$(MAKE) --no-print-directory urls

down: .env ## Stop the stack and delete its volumes
	$(COMPOSE) down -v

logs: .env ## Follow stack logs
	$(COMPOSE) logs -f --tail=100

stack-burst: .env ## Simulated burst through the local API Gateway -> Kinesis -> ... -> ClickHouse
	uv run fleet-bridge --source simulator --sink api --max-events 400

e2e: .env ## End-to-end smoke test against `make up`
	./scripts/e2e_smoke.sh

stack-live-burst: .env ## Live HSL burst through the local API Gateway
	uv run fleet-bridge --source hsl-live --sink api --max-events 400 --duration-sec 20

# ---------------------------------------------------------------- Airflow
airflow-dags: .env ## List DAGs, their schedules and import errors
	$(AIRFLOW) dags list
	$(AIRFLOW) dags list-import-errors

airflow-test: .env ## DAG integrity tests inside the Airflow image (DagBag, idempotency steps, Cosmos render)
	$(COMPOSE) exec -T airflow-scheduler python -m pytest -q -p no:cacheprovider /opt/airflow/tests

airflow-trigger: .env ## Trigger a DAG now: make airflow-trigger DAG=fleet_lakehouse_ingest
	@test -n "$(DAG)" || (echo "Usage: make airflow-trigger DAG=<dag_id> [CONF='{...}']"; exit 1)
	$(AIRFLOW) dags unpause $(DAG) >/dev/null
	$(AIRFLOW) dags trigger $(DAG) $(if $(CONF),--conf '$(CONF)',)

# ---------------------------------------------------------------- ClickHouse & dbt
ch-migrate: .env ## Apply clickhouse/init/*.sql to CLICKHOUSE_HOST
	uv run fleet-ch-migrate

dbt-build: .env ## Build + test dbt Gold marts and check source freshness
	$(LOAD_ENV) $(DBT) build $(DBT_ARGS)
	$(LOAD_ENV) $(DBT) source freshness $(DBT_ARGS)

dbt-docs: .env ## Generate self-contained static dbt docs site
	$(LOAD_ENV) $(DBT) docs generate --static $(DBT_ARGS)

# ---------------------------------------------------------------- Lambda & Terraform
lambda-bundle: ## Build dist/lambda_bundle.zip (arm64, python3.12)
	./scripts/build_lambda_bundle.sh

ops-bundle: ## Build dist/ops_bundle.tar.gz (Airflow DAGs, dbt, Grafana) for the AWS ops host
	./scripts/build_ops_bundle.sh

tf-fmt: ## Terraform format check
	terraform fmt -check -recursive $(TF_DIR)

tf-validate: ## Validate bootstrap + every environment (no backend, no AWS calls)
	@test -f dist/lambda_bundle.zip || $(MAKE) lambda-bundle
	@$(MAKE) --no-print-directory ops-bundle
	@for d in bootstrap environments/dev environments/prod; do \
	  echo "== $$d"; \
	  (cd $(TF_DIR)/$$d && terraform init -backend=false -input=false >/dev/null && terraform validate) || exit 1; \
	done

github-vars: ## Write dist/github-actions.env (GitHub Actions variables) from the bootstrap outputs: [ALERT_EMAIL=..] [ENABLE_CD=1]
	./scripts/export_github_vars.sh $(if $(ALERT_EMAIL),--alert-email $(ALERT_EMAIL)) $(if $(ENABLE_CD),--enable-cd)

tf-plan: lambda-bundle ops-bundle ## Read-only plan for ENV=dev|prod (needs AWS credentials + TF_STATE_BUCKET)
	@test -n "$(TF_STATE_BUCKET)" || (echo "Set TF_STATE_BUCKET (bootstrap output)"; exit 1)
	cd $(TF_DIR)/environments/$(ENV) && \
	  terraform init -input=false -backend-config=backend.hcl -backend-config="bucket=$(TF_STATE_BUCKET)" && \
	  terraform plan -input=false

clean: ## Remove local data and build artifacts
	rm -rf data/ dist/ build/ .pytest_cache/ .mypy_cache/ .ruff_cache/ airflow/include/sql/dbt/target airflow/include/sql/dbt/logs
