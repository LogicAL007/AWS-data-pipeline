from __future__ import annotations

import os
from pathlib import Path


def read_sql(name: str, **placeholders: str) -> list[str]:
    """Load `FLEET_SQL_DIR/<name>`, substitute `{{PLACEHOLDERS}}`, and split into statements."""
    text = (Path(os.environ["FLEET_SQL_DIR"]) / name).read_text(encoding="utf-8")
    values = {"CLICKHOUSE_DATABASE": os.environ["CLICKHOUSE_DATABASE"], **placeholders}
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    statements: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("--"):
            continue
        current.append(line)
        if line.rstrip().endswith(";"):
            statements.append("\n".join(current).rstrip().rstrip(";"))
            current = []
    if current:
        statements.append("\n".join(current))
    return statements
