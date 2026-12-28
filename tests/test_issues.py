from __future__ import annotations

import httpx
import pytest

from mcp_wrapper.auth import OAuth2TokenManager
from mcp_wrapper.clients import HttpIssueClient, MockIssueClient
from mcp_wrapper.resilience import ToolError
from mcp_wrapper.schemas import (
    CreateIssueInput,
    GetIssueInput,
    IssueProvider,
    SearchIssuesInput,
)
from mcp_wrapper.tools.issues import IssueTool


async def test_mock_search_get_create():
    tool = IssueTool(MockIssueClient())
    found = await tool.search(SearchIssuesInput(provider="jira", query="login"))
    assert found.count == 1 and found.issues[0].id == "DEMO-1"
    got = await tool.get(GetIssueInput(provider="github", issue_id="42"))
    assert got.issue.title == "Flaky CI on Windows"
    created = await tool.create(CreateIssueInput(provider="github", title="New bug"))
    assert created.ok and created.issue.title == "New bug"
    assert (
        await tool.get(GetIssueInput(provider="github", issue_id=created.issue.id))
    ).issue.id == created.issue.id


async def test_mock_get_missing_raises_not_found():
    tool = IssueTool(MockIssueClient())
    with pytest.raises(ToolError) as ei:
        await tool.get(GetIssueInput(provider="jira", issue_id="NOPE-9"))
    assert ei.value.error_code == "NOT_FOUND" and ei.value.retryable is False


async def test_http_500_retried_then_succeeds(real_settings):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500, json={"error": "boom token=should-not-leak"})
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "number": 7,
                        "title": "Recovered",
                        "state": "open",
                        "html_url": "u",
                        "labels": [],
                    }
                ]
            },
        )

    client = HttpIssueClient(real_settings, transport=httpx.MockTransport(handler))
    issues = await client.search(IssueProvider.GITHUB, "x", 5, "owner/repo")
    assert issues[0].title == "Recovered" and calls["n"] == 3


async def test_http_429_exhausts_retries_as_rate_limited(real_settings):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429, json={})

    client = HttpIssueClient(real_settings, transport=httpx.MockTransport(handler))
    with pytest.raises(ToolError) as ei:
        await client.search(IssueProvider.GITHUB, "x", 5, "owner/repo")
    assert ei.value.error_code == "RATE_LIMITED" and ei.value.retryable is True
    assert calls["n"] == 4  # 1 + 3 retries


async def test_http_timeout_is_retryable(real_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client = HttpIssueClient(real_settings, transport=httpx.MockTransport(handler))
    with pytest.raises(ToolError) as ei:
        await client.search(IssueProvider.GITHUB, "x", 5, "owner/repo")
    assert ei.value.error_code == "TIMEOUT" and ei.value.retryable is True


async def test_oauth_401_refreshes_once_and_retries(real_settings):
    token_calls = {"n": 0}
    api_calls = {"n": 0, "auth": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if "oauth/token" in str(request.url):
            token_calls["n"] += 1
            return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})
        api_calls["n"] += 1
        api_calls["auth"].append(request.headers.get("authorization"))
        if api_calls["n"] == 1:
            return httpx.Response(401, json={})
        return httpx.Response(
            200,
            json={
                "issues": [
                    {"key": "DEMO-1", "fields": {"summary": "T", "status": {"name": "open"}}}
                ]
            },
        )

    oauth = OAuth2TokenManager(real_settings, transport=httpx.MockTransport(handler))
    oauth._access_token = "stale"  # noqa: SLF001
    from datetime import UTC, datetime, timedelta

    oauth._expires_at = datetime.now(UTC) + timedelta(hours=1)  # noqa: SLF001
    client = HttpIssueClient(real_settings, transport=httpx.MockTransport(handler), oauth=oauth)
    issues = await client.search(IssueProvider.JIRA, "", 5, "DEMO")
    assert issues[0].id == "DEMO-1"
    assert token_calls["n"] == 1  # refreshed exactly once
    assert api_calls["auth"][-1] == "Bearer fresh"


async def test_api_key_401_is_non_retryable_envelope(real_settings):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={})

    client = HttpIssueClient(real_settings, transport=httpx.MockTransport(handler))
    with pytest.raises(ToolError) as ei:
        await client.search(IssueProvider.GITHUB, "x", 5, "owner/repo")
    assert ei.value.error_code == "AUTH_FAILED" and ei.value.retryable is False
    assert calls["n"] == 1  # no retry/refresh for API-key auth
    assert ei.value.to_envelope().model_dump(mode="json")["ok"] is False
