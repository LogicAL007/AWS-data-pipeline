from __future__ import annotations

import httpx
import pytest
from airflow_api_client import PAGE_SIZE, AirflowApiClient


def make_client(handler: httpx.MockTransport) -> AirflowApiClient:
    """Build an ``AirflowApiClient`` that talks to a mock transport.

    Args:
        handler: Mock transport that answers the client's requests.

    Returns:
        A client with test credentials.
    """
    return AirflowApiClient("http://airflow", "admin", "secret", transport=handler)


def test_paginates_with_one_login_and_encoded_run_id() -> None:
    """Test that task instances are paged, the client logs in once and the run id is URL-encoded."""
    total = PAGE_SIZE * 2 + 5
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        """Answer the login request and serve task instances page by page.

        Args:
            request: Request sent by the client.

        Returns:
            A token response for ``/auth/token``, otherwise one page of task instances.
        """
        seen.append(request)
        if request.url.path == "/auth/token":
            return httpx.Response(201, json={"access_token": "jwt"})
        offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
        batch = [{"task_id": f"t{i}"} for i in range(offset, min(offset + limit, total))]
        return httpx.Response(200, json={"task_instances": batch, "total_entries": total})

    with make_client(httpx.MockTransport(handle)) as api:
        instances = api.get_task_instances("dag", "scheduled__2026-01-01T00:00:00+00:00")

    assert [t["task_id"] for t in instances] == [f"t{i}" for i in range(total)]
    logins = [r for r in seen if r.url.path == "/auth/token"]
    pages = [r for r in seen if r.url.path != "/auth/token"]
    assert len(logins) == 1 and len(pages) == 3
    assert all(r.headers["Authorization"] == "Bearer jwt" for r in pages)
    assert "%3A" in str(pages[0].url) and "%2B" in str(pages[0].url)


def test_http_errors_raise() -> None:
    """Test that an error status from the API raises ``httpx.HTTPStatusError``."""
    handler = httpx.MockTransport(lambda request: httpx.Response(401, json={"detail": "bad credentials"}))
    with make_client(handler) as api, pytest.raises(httpx.HTTPStatusError):
        api.get_task_instances("dag", "run")
