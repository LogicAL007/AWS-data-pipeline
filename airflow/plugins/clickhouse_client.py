from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import clickhouse_connect
from clickhouse_connect.driver.binding import finalize_query
from clickhouse_connect.driver.client import Client

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_SEC = 10
QUERY_TIMEOUT_SEC = 600
SECRET_ENV_VARS = ("CLICKHOUSE_S3_ACCESS_KEY", "CLICKHOUSE_S3_SECRET_KEY")


def redact(text: str) -> str:
    """Hide the S3 credentials that appear inside s3() calls."""
    key, secret = (os.environ.get(name, "") for name in SECRET_ENV_VARS)
    if key and secret:
        text = text.replace(f"'{key}', '{secret}'", "'[REDACTED]', '[REDACTED]'")
    return text


def _describe(query: str, parameters: dict[str, Any] | None) -> str:
    """The statement as it appears in the task log."""
    statement = query.strip()
    if parameters and "%(" in statement:
        statement = str(finalize_query(statement, parameters))
    elif parameters:
        statement += f"\n-- parameters: {parameters}"
    return redact(statement)


def _logged(method: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a ClickHouse client method so every query is logged before it runs.

    Args:
        method: The client's ``command`` or ``query`` method.

    Returns:
        A function with the same call signature that logs the query, then calls ``method``.
    """
    def run(query: str, *args: Any, **kwargs: Any) -> Any:
        """Log the query (S3 keys redacted, parameters filled in) and execute it.

        Args:
            query: SQL statement to run.
            *args: Positional arguments passed through to the client method.
            **kwargs: Keyword arguments passed through; ``parameters`` is used for the log line.

        Returns:
            Whatever the wrapped client method returns.
        """
        logger.info("Running ClickHouse query:\n%s", _describe(query, kwargs.get("parameters")))
        return method(query, *args, **kwargs)

    return run


@contextmanager
def get_clickhouse_client() -> Iterator[Client]:
    """Client configured from the container environment (repo .env / ops host .env).

    The connection is closed when the `with` block exits, including on errors.
    """
    client = clickhouse_connect.get_client(
        host=os.environ["CLICKHOUSE_HOST"],
        port=int(os.environ["CLICKHOUSE_PORT"]),
        username=os.environ["CLICKHOUSE_USER"],
        password=os.environ["CLICKHOUSE_PASSWORD"],
        database=os.environ["CLICKHOUSE_DATABASE"],
        connect_timeout=CONNECT_TIMEOUT_SEC,
        send_receive_timeout=QUERY_TIMEOUT_SEC,
    )
    client.command = _logged(client.command)
    client.query = _logged(client.query)
    try:
        yield client
    finally:
        client.close()
