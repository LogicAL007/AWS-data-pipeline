# Airflow 3 image for the fleet platform.
#   /opt/dbt-venv   : dbt-core + dbt-clickhouse (run by Cosmos)
#   Airflow env     : + astronomer-cosmos
# dbt lives outside Airflow's environment so it cannot break Airflow's pinned deps. DAG code
# (include/sql SQL files + @task functions) runs in Airflow's environment with clickhouse-connect.
# airflow/{dags,include,plugins,tests} are mounted at runtime; include/ holds shared code + dbt.
FROM apache/airflow:3.4.0-python3.12

USER root
RUN mkdir -p /opt/dbt-venv /tmp/dbt && chown -R airflow:root /opt/dbt-venv /tmp/dbt
USER airflow

RUN pip install --no-cache-dir "uv>=0.5,<1"

# Astronomer Cosmos renders the dbt project as Airflow tasks. It lives in Airflow's environment
# (pinned to the image's Airflow version); dbt itself stays in /opt/dbt-venv (dbt_executable_path).
RUN pip install --no-cache-dir "apache-airflow==${AIRFLOW_VERSION}" "astronomer-cosmos==1.16.0" \
    "clickhouse-connect>=0.8,<1" "pytest>=8.3"

# dbt (changes rarely: own layer)
RUN uv venv --python /usr/local/bin/python /opt/dbt-venv \
    && uv pip install --no-cache --python /opt/dbt-venv/bin/python "dbt-core~=1.12.0" "dbt-clickhouse~=1.10.0"

WORKDIR /opt/airflow
ENV DBT_SEND_ANONYMOUS_USAGE_STATS=False
