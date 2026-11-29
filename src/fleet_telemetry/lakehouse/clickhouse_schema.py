"""Apply ClickHouse DDL files statement-by-statement (`fleet-ch-migrate`).

The ClickHouse HTTP interface executes one statement per request, so SQL files are split on
statement-terminating semicolons and sent individually. Used by CI and workstations; the Docker
image and EC2 cloud-init use `clickhouse-client --multiquery` against the same files.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Any

from fleet_telemetry.config import Settings, configure_logging, get_settings

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SCHEMA_DIR = REPO_ROOT / "clickhouse" / "init"


def split_sql_statements(sql: str) -> list[str]:
    """Split a SQL script into statements, dropping `--` comment-only lines.

    Statements must end with `;` at the end of a line (the convention used in `clickhouse/`).
    """
    statements: list[str] = []
    current: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        current.append(line)
        if stripped.endswith(";"):
            statement = "\n".join(current).strip().rstrip(";").strip()
            if statement:
                statements.append(statement)
            current = []
    tail = "\n".join(current).strip()
    if tail:
        statements.append(tail)
    return statements


def get_clickhouse_client(settings: Settings, database: str | None = None, connect_timeout: float = 5.0) -> Any:
    """Create a `clickhouse_connect` client from settings."""
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password.get_secret_value(),
        database=database if database is not None else "default",
        connect_timeout=connect_timeout,
    )


def render_sql_template(sql: str, database: str) -> str:
    """Substitute `{{CLICKHOUSE_DATABASE}}` with the target ClickHouse database name."""
    return sql.replace("{{CLICKHOUSE_DATABASE}}", database)


def apply_sql_file(client: Any, path: Path, database: str = "fleet_analytics_dev") -> int:
    """Execute every statement in `path`; return the number executed."""
    sql = render_sql_template(path.read_text(encoding="utf-8"), database)
    statements = split_sql_statements(sql)
    for statement in statements:
        client.command(statement)
    logger.info("Applied %d statements from %s (database=%s)", len(statements), path, database)
    return len(statements)


def apply_schema_dir(
    client: Any,
    schema_dir: Path = DEFAULT_SCHEMA_DIR,
    database: str = "fleet_analytics_dev",
) -> int:
    """Apply all `*.sql` files in lexical order (01_..., 02_...)."""
    return sum(apply_sql_file(client, p, database=database) for p in sorted(schema_dir.glob("*.sql")))


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = argparse.ArgumentParser(prog="fleet-ch-migrate", description="Apply ClickHouse DDL files.")
    parser.add_argument("--schema-dir", type=Path, default=DEFAULT_SCHEMA_DIR)
    parser.add_argument("--database", type=str, default=None, help="Target ClickHouse database (defaults to CLICKHOUSE_DATABASE).")
    parser.add_argument("files", nargs="*", type=Path, help="Specific SQL files (default: all in --schema-dir).")
    args = parser.parse_args(argv)

    settings = get_settings()
    database = args.database or settings.clickhouse_database
    client = get_clickhouse_client(settings)
    if args.files:
        total = sum(apply_sql_file(client, f, database=database) for f in args.files)
    else:
        total = apply_schema_dir(client, args.schema_dir, database=database)
    logger.info("ClickHouse migration complete (%d statements, database=%s)", total, database)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
