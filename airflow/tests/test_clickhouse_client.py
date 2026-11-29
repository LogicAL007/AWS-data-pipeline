"""get_clickhouse_client: configured from the environment and always closed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import clickhouse_client
import pytest


def test_configures_from_env_and_closes_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}
    closed: list[bool] = []

    def fake_get_client(**kwargs: Any) -> SimpleNamespace:
        seen.update(kwargs)
        return SimpleNamespace(close=lambda: closed.append(True), command=print, query=print)

    monkeypatch.setattr(clickhouse_client.clickhouse_connect, "get_client", fake_get_client)
    monkeypatch.setenv("CLICKHOUSE_HOST", "ch.example")
    monkeypatch.setenv("CLICKHOUSE_PORT", "8123")

    with pytest.raises(RuntimeError), clickhouse_client.get_clickhouse_client():
        raise RuntimeError("query failed")

    assert closed == [True]
    assert seen["host"] == "ch.example" and seen["port"] == 8123
    assert seen["connect_timeout"] == clickhouse_client.CONNECT_TIMEOUT_SEC


def test_queries_are_logged_unformatted_and_redacted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[str] = []
    fake = SimpleNamespace(close=lambda: None, command=lambda q, **k: ran.append(q), query=lambda q, **k: ran.append(q))
    monkeypatch.setattr(clickhouse_client.clickhouse_connect, "get_client", lambda **_: fake)
    monkeypatch.setenv("CLICKHOUSE_S3_ACCESS_KEY", "AKIAKEY")
    monkeypatch.setenv("CLICKHOUSE_S3_SECRET_KEY", "topsecret")

    with caplog.at_level("INFO"), clickhouse_client.get_clickhouse_client() as client:
        client.command("select a   ,b from s3('u', 'AKIAKEY', 'topsecret', 'Parquet')")
        client.command("INSERT INTO t (a) VALUES (%(a)s)", parameters={"a": "x"})

    assert "topsecret" in ran[0]  # executed unchanged
    logged = caplog.text
    assert "select a   ,b" in logged  # not reformatted
    assert "topsecret" not in logged and "[REDACTED]" in logged
    assert "VALUES ('x')" in logged
