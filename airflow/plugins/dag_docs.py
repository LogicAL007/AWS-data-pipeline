"""DAG documentation read from `include/docs/<dag_id>.md`.

    from dag_docs import load_dag_docs

    docs = load_dag_docs("my_dag")
    with DAG(..., description=docs.description, doc_md=docs.doc_md):

The first plain paragraph line of the file is the short description; the whole file is `doc_md`.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NamedTuple


class DagDocs(NamedTuple):
    description: str
    doc_md: str


def load_dag_docs(dag_id: str) -> DagDocs:
    """Read a DAG's markdown file; fails at parse time if it is missing or has no summary line."""
    path = Path(os.environ["FLEET_DOCS_DIR"]) / f"{dag_id}.md"
    text = path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            return DagDocs(description=line.strip(), doc_md=text)
    raise ValueError(f"{path} has no description line")
