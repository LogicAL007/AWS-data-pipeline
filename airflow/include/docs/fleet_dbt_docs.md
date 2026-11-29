# fleet_dbt_docs

Builds and publishes the static dbt Docs catalog and interactive Kimball lineage site after the dbt marts refresh.

## When it runs
Asset-scheduled: starts whenever `fleet_dbt_transform` completes and updates the `clickhouse_dbt_marts` asset. Can also be triggered on demand (`make airflow-trigger DAG=fleet_dbt_docs`).

## Steps
```text
start -> wait_for_previous_run -> generate_dbt_docs -> log_run -> end
```

| Task | What it does |
| :--- | :--- |
| `start` | Marks the beginning of the run. |
| `wait_for_previous_run` | Waits until the previous run of this DAG has finished, whatever its outcome. |
| `generate_dbt_docs` | Runs `dbt docs generate --static` (with writable `/tmp` target/log paths) and atomically swaps `index.html` into the shared `dbt-docs` nginx volume (`DBT_DOCS_OUT_DIR`). |
| `log_run` | Runs even if docs generation failed. Saves one row for the DAG run to `dag_run_log`, then fails if any task failed. |
| `end` | Marks the end of the run. Only succeeds if `log_run` did. |

## Why a separate DAG?
Decoupling catalog generation from `fleet_dbt_transform` ensures that a metadata or docs rendering failure never blocks or fails production Kimball mart builds.

## Serving
Served as a static site by the `dbt-docs` nginx container (`http://localhost:8085` locally; VPC-internal port `8085` on the AWS ops host).
