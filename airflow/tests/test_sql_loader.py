from __future__ import annotations

from pathlib import Path

import pytest
from sql_loader import read_sql


def test_read_sql_strips_comments_substitutes_placeholders_and_splits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test that ``read_sql`` drops comments, fills placeholders and splits the file into statements."""
    sql_file = tmp_path / "example.sql"
    sql_file.write_text(
        "-- leading comment\n"
        "DROP TABLE IF EXISTS {{CLICKHOUSE_DATABASE}}.{{TABLE}};\n\n"
        "  -- indented comment\n"
        "SELECT '{{VAL}}'\n"
        "FROM system.one;\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("FLEET_SQL_DIR", str(tmp_path))
    monkeypatch.setenv("CLICKHOUSE_DATABASE", "fleet_analytics_dev")

    stmts = read_sql("example.sql", TABLE="t1", VAL="ok")
    assert stmts == ["DROP TABLE IF EXISTS fleet_analytics_dev.t1", "SELECT 'ok'\nFROM system.one"]
