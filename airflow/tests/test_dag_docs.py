from __future__ import annotations

import pytest
from airflow.models import DagBag
from dag_docs import load_dag_docs

DAG_IDS = ["fleet_lakehouse_ingest", "fleet_dbt_transform", "fleet_dbt_docs"]


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    """Load the DAGs from the Airflow image's DAG folder once per module.

    Returns:
        The parsed DAG bag.
    """
    return DagBag(dag_folder="/opt/airflow/dags")


@pytest.mark.parametrize("dag_id", DAG_IDS)
def test_docs_are_used_and_match_the_tasks(dagbag: DagBag, dag_id: str) -> None:
    """Test that each DAG takes its description and docs from ``include/docs`` and documents every task and dbt node.

    Args:
        dagbag: Parsed DAGs.
        dag_id: DAG under test.
    """
    dag, docs = dagbag.get_dag(dag_id), load_dag_docs(dag_id)
    assert dag.description == docs.description
    assert dag.doc_md.strip() == docs.doc_md.strip()
    names = {t.task_id.split(".")[0] for t in dag.tasks} | {
        t.task_id.split(".")[1].removesuffix("_run").removesuffix("_seed") for t in dag.tasks if "." in t.task_id
    }
    undocumented = sorted(n for n in names if f"`{n}`" not in docs.doc_md)
    assert not undocumented, f"missing from include/docs/{dag_id}.md: {undocumented}"
