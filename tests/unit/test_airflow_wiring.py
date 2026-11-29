from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).parents[2]
AIRFLOW = REPO_ROOT / "airflow"


def test_layout_dags_only_in_dags_folder() -> None:
    """Test that only the pipeline DAGs live in ``dags/`` and the dbt project lives under ``include/``."""
    assert sorted(p.name for p in (AIRFLOW / "dags").glob("*.py")) == [
        "fleet_dbt_docs.py",
        "fleet_dbt_transform.py",
        "fleet_lakehouse_ingest.py",
    ]
    assert (AIRFLOW / "include" / "sql" / "dbt" / "dbt_project.yml").exists()
    assert not (AIRFLOW / "include" / "fleet_airflow").exists()
    assert not (REPO_ROOT / "dbt").exists()


def test_dags_read_sql_files_that_exist() -> None:
    """Test that every SQL file the DAGs and plugins read exists, and that no SQL lives in ``dags/``."""
    sql_dir = AIRFLOW / "include" / "sql" / "clickhouse"
    sources = [*(AIRFLOW / "dags").glob("*.py"), *(AIRFLOW / "plugins").glob("*.py")]
    referenced = {m for f in sources for m in re.findall(r'read_sql\("([a-z0-9_/]+\.sql)"', f.read_text())}
    assert {"fleet_ingester/01_stage.sql", "fleet_ingester/02_load.sql", "run_log/create.sql", "run_log/insert.sql"} <= referenced
    missing = {name for name in referenced if not (sql_dir / name).exists()}
    assert not missing, f"DAGs read missing SQL files: {sorted(missing)}"
    assert not list((AIRFLOW / "dags").rglob("*.sql")), "SQL belongs in include/sql/clickhouse"


def test_airflow_env_example_defines_every_dag_variable() -> None:
    """Test that every environment variable the DAGs read is defined in ``airflow/.env.example`` or the ops compose file."""
    example = {
        line.split("=", 1)[0].strip()
        for line in (AIRFLOW / ".env.example").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#") and "=" in line
    }
    sources = [*(AIRFLOW / "dags").glob("*.py"), *(AIRFLOW / "plugins").glob("*.py")]
    required = {m for f in sources for m in re.findall(r'os\.environ\["([A-Z0-9_]+)"\]', f.read_text())}
    assert {"FLEET_RAW_EVENTS_ASSET_NAME", "FLEET_RAW_EVENTS_ASSET_URI", "FLEET_INGEST_SCHEDULE"} <= required
    compose_env = set(re.findall(r"^\s+([A-Z][A-Z0-9_]+):", (REPO_ROOT / "docker" / "compose.ops.yml").read_text(), re.M))
    missing = required - example - compose_env
    assert not missing, f"DAG env vars defined nowhere: {sorted(missing)}"


def test_sql_comments_have_no_placeholders() -> None:
    """Placeholders are substituted textually: a multi-line value in a comment becomes live SQL."""
    offenders = [
        f"{path.name}:{number}"
        for path in (AIRFLOW / "include" / "sql" / "clickhouse").rglob("*.sql")
        for number, line in enumerate(path.read_text().splitlines(), start=1)
        if line.lstrip().startswith("--") and "{{" in line
    ]
    assert not offenders, f"remove {{{{...}}}} from SQL comments: {offenders}"
