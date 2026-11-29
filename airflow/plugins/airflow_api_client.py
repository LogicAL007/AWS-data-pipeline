from __future__ import annotations

import os
from types import TracebackType
from typing import Any, Self
from urllib.parse import quote

import httpx

PAGE_SIZE = 100  # Airflow's default `[api] maximum_page_limit`; larger limits are capped to it
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
CONNECT_RETRIES = 3


class AirflowApiClient:
    """Authenticated, paginating client for the Airflow public API.

    Logs in lazily with a username / password (JWT bearer token). HTTP errors raise
    `httpx.HTTPStatusError`, so the calling task fails and Airflow applies its retries.
    """

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._username = username
        self._password = password
        self._http = httpx.Client(
            base_url=base_url,
            timeout=TIMEOUT,
            transport=transport or httpx.HTTPTransport(retries=CONNECT_RETRIES),
        )

    @classmethod
    def from_env(cls) -> Self:
        """Configure from the container environment (airflow/.env and compose.ops.yml)."""
        return cls(
            base_url=os.environ["AIRFLOW_API_URL"],
            username=os.environ["AIRFLOW_API_USER"],
            password=os.environ["AIRFLOW_API_PASSWORD"],
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _authenticate(self) -> None:
        if "Authorization" in self._http.headers:
            return
        response = self._http.post(
            "/auth/token", json={"username": self._username, "password": self._password}
        )
        response.raise_for_status()
        self._http.headers["Authorization"] = f"Bearer {response.json()['access_token']}"

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        self._authenticate()
        response = self._http.get(path, params=params)
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        return body

    def get_dag_run(self, dag_id: str, run_id: str) -> dict[str, Any]:
        """One DAG run (run type, state, start / end date)."""
        return self._get(f"/api/v2/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}", {})

    def get_task_instances(self, dag_id: str, run_id: str) -> list[dict[str, Any]]:
        """Every task instance of a DAG run (state, start/end date, duration, try number)."""
        path = f"/api/v2/dags/{quote(dag_id, safe='')}/dagRuns/{quote(run_id, safe='')}/taskInstances"
        instances: list[dict[str, Any]] = []
        while True:
            page = self._get(path, {"limit": PAGE_SIZE, "offset": len(instances)})
            batch = page["task_instances"]
            instances.extend(batch)
            if not batch or len(instances) >= page["total_entries"]:
                return instances
