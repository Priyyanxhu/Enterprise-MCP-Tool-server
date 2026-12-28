"""Async upstream clients behind protocols, with an in-memory mock mode.

Tools depend only on :class:`IssueClient` / :class:`NotificationClient`,
so the whole repo runs without credentials (``mock_mode=True``) and tests
inject ``httpx.MockTransport`` clients. Real clients map HTTP statuses to
the structured error contract and retry OAuth2 once on 401.
"""

from __future__ import annotations

import itertools
from typing import Any, Protocol, runtime_checkable

import httpx

from mcp_wrapper.auth import ApiKeyProvider, OAuth2TokenManager
from mcp_wrapper.config import Settings
from mcp_wrapper.resilience import (
    ErrorCode,
    ToolError,
    TransientError,
    call_with_retries,
    map_http_status,
)
from mcp_wrapper.schemas import (
    CreateIssueInput,
    IssueItem,
    IssueProvider,
    NotificationChannel,
    SendNotificationInput,
)


@runtime_checkable
class IssueClient(Protocol):
    async def search(
        self,
        inp_provider: IssueProvider,
        query: str,
        max_results: int,
        project_repository: str | None,
    ) -> list[IssueItem]: ...

    async def get(
        self, provider: IssueProvider, issue_id: str, project_repository: str | None
    ) -> IssueItem: ...

    async def create(self, inp: CreateIssueInput) -> IssueItem: ...


@runtime_checkable
class NotificationClient(Protocol):
    async def send(self, inp: SendNotificationInput) -> str: ...


# --- Mock issue client ------------------------------------------------------
_SEED_ISSUES: list[IssueItem] = [
    IssueItem(
        id="DEMO-1",
        title="Fix login timeout",
        status="open",
        provider=IssueProvider.JIRA,
        url="https://example.atlassian.net/browse/DEMO-1",
        assignee="alice",
        labels=["auth"],
        created_at="2026-01-01T09:00:00Z",
        project_repository="DEMO",
    ),
    IssueItem(
        id="DEMO-2",
        title="Add retry backoff to API client",
        status="in_progress",
        provider=IssueProvider.JIRA,
        url="https://example.atlassian.net/browse/DEMO-2",
        labels=["reliability"],
        created_at="2026-01-02T09:00:00Z",
        project_repository="DEMO",
    ),
    IssueItem(
        id="42",
        title="Flaky CI on Windows",
        status="open",
        provider=IssueProvider.GITHUB,
        url="https://github.com/owner/repo/issues/42",
        assignee="bob",
        labels=["ci"],
        created_at="2026-01-03T09:00:00Z",
        project_repository="owner/repo",
    ),
    IssueItem(
        id="43",
        title="Document MCP tools",
        status="closed",
        provider=IssueProvider.GITHUB,
        url="https://github.com/owner/repo/issues/43",
        labels=["docs"],
        created_at="2026-01-04T09:00:00Z",
        project_repository="owner/repo",
    ),
]


class MockIssueClient:
    def __init__(self, seed: list[IssueItem] | None = None) -> None:
        self._issues: dict[tuple[IssueProvider, str], IssueItem] = {
            (i.provider, i.id): i.model_copy(deep=True) for i in (seed or _SEED_ISSUES)
        }
        self._counter = itertools.count(100)

    async def search(
        self, provider: IssueProvider, query: str, max_results: int, project_repository: str | None
    ) -> list[IssueItem]:
        q = query.lower()
        out = [
            i
            for (p, _), i in self._issues.items()
            if p == provider
            and (not q or q in i.title.lower())
            and (not project_repository or i.project_repository == project_repository)
        ]
        return out[:max_results]

    async def get(
        self, provider: IssueProvider, issue_id: str, project_repository: str | None
    ) -> IssueItem:
        issue = self._issues.get((provider, issue_id))
        if issue is None:
            raise ToolError(
                ErrorCode.NOT_FOUND,
                f"issue {issue_id!r} not found",
                retryable=False,
                source="issues-client",
            )
        return issue

    async def create(self, inp: CreateIssueInput) -> IssueItem:
        n = next(self._counter)
        prefix = "DEMO-" if inp.provider == IssueProvider.JIRA else ""
        issue = IssueItem(
            id=f"{prefix}{n}",
            title=inp.title,
            status="open",
            provider=inp.provider,
            url="",
            assignee=inp.assignee,
            labels=list(inp.labels),
            project_repository=inp.project_repository or "",
        )
        self._issues[(inp.provider, issue.id)] = issue
        return issue


# --- HTTP issue client ------------------------------------------------------
class HttpIssueClient:
    """Jira via OAuth2, GitHub via API key. Retries transient errors (Tenacity
    at the tool layer is avoided to prevent double-retry; this client owns it)
    and refreshes OAuth2 exactly once on 401."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        oauth: OAuth2TokenManager | None = None,
        api_key: ApiKeyProvider | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._s = settings
        self._transport = transport
        self._oauth = oauth or OAuth2TokenManager(settings, transport=transport)
        self._api_key = api_key or ApiKeyProvider.from_settings(settings)
        self._client = client

    async def _headers_for(self, provider: IssueProvider) -> dict[str, str]:
        if provider == IssueProvider.JIRA:
            return await self._oauth.authorization_headers()
        return self._api_key.get_headers()

    def _base(self, provider: IssueProvider) -> str:
        return (
            self._s.jira_base_url if provider == IssueProvider.JIRA else self._s.github_api_base_url
        ).rstrip("/")

    async def _request_json(
        self,
        provider: IssueProvider,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> Any:
        source = "jira-client" if provider == IssueProvider.JIRA else "github-client"

        async def _once(refreshed: bool) -> Any:
            headers = await self._headers_for(provider)
            headers["Accept"] = "application/json"
            try:
                if self._client is not None:
                    resp = await self._client.request(
                        method,
                        f"{self._base(provider)}{path}",
                        params=params,
                        json=json,
                        headers=headers,
                    )
                else:
                    async with httpx.AsyncClient(
                        transport=self._transport, timeout=self._s.request_timeout_seconds
                    ) as client:
                        resp = await client.request(
                            method,
                            f"{self._base(provider)}{path}",
                            params=params,
                            json=json,
                            headers=headers,
                        )
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                if isinstance(exc, httpx.TimeoutException):
                    raise TransientError(
                        "upstream request timed out", source=source, error_code=ErrorCode.TIMEOUT
                    ) from exc
                raise TransientError(
                    f"network error: {exc.__class__.__name__}", source=source
                ) from exc
            if resp.status_code == 401 and provider == IssueProvider.JIRA and not refreshed:
                await self._oauth.refresh()  # retry once with a fresh token
                return await _once(refreshed=True)
            if resp.status_code >= 400:
                raise map_http_status(resp.status_code, source)
            return resp.json() if resp.content else {}

        return await call_with_retries(
            lambda: _once(False), source=source, max_retries=self._s.max_retries, initial_wait=0.05
        )

    @staticmethod
    def _to_item(provider: IssueProvider, raw: dict[str, Any], repo: str) -> IssueItem:
        if provider == IssueProvider.GITHUB:
            return IssueItem(
                id=str(raw.get("number", raw.get("id", ""))),
                title=str(raw.get("title", "")),
                status=str(raw.get("state", "open")),
                provider=provider,
                url=str(raw.get("html_url", "")),
                labels=[
                    str(lbl.get("name", lbl)) if isinstance(lbl, dict) else str(lbl)
                    for lbl in raw.get("labels", [])
                ],
                project_repository=repo,
            )
        fields = raw.get("fields", raw)
        return IssueItem(
            id=str(raw.get("key", raw.get("id", ""))),
            title=str(fields.get("summary", "")),
            status=str((fields.get("status") or {}).get("name", "open")),
            provider=provider,
            url=str(raw.get("self", "")),
            project_repository=repo,
        )

    async def search(
        self, provider: IssueProvider, query: str, max_results: int, project_repository: str | None
    ) -> list[IssueItem]:
        repo = project_repository or (
            self._s.jira_project_key
            if provider == IssueProvider.JIRA
            else self._s.github_default_repository
        )
        if provider == IssueProvider.GITHUB:
            raw = await self._request_json(
                provider,
                "GET",
                "/search/issues",
                params={"q": query or "is:issue", "per_page": max_results},
            )
            items = raw.get("items", []) if isinstance(raw, dict) else []
        else:
            raw = await self._request_json(
                provider,
                "GET",
                "/rest/api/3/search",
                params={"jql": query or "ORDER BY created DESC", "maxResults": max_results},
            )
            items = raw.get("issues", []) if isinstance(raw, dict) else []
        return [self._to_item(provider, i, repo) for i in items]

    async def get(
        self, provider: IssueProvider, issue_id: str, project_repository: str | None
    ) -> IssueItem:
        repo = project_repository or (
            self._s.jira_project_key
            if provider == IssueProvider.JIRA
            else self._s.github_default_repository
        )
        path = (
            f"/repos/{repo}/issues/{issue_id}"
            if provider == IssueProvider.GITHUB
            else f"/rest/api/3/issue/{issue_id}"
        )
        raw = await self._request_json(provider, "GET", path)
        return self._to_item(provider, raw, repo)

    async def create(self, inp: CreateIssueInput) -> IssueItem:
        repo = inp.project_repository or (
            self._s.jira_project_key
            if inp.provider == IssueProvider.JIRA
            else self._s.github_default_repository
        )
        if inp.provider == IssueProvider.GITHUB:
            raw = await self._request_json(
                inp.provider,
                "POST",
                f"/repos/{repo}/issues",
                json={"title": inp.title, "body": inp.description, "labels": inp.labels},
            )
        else:
            raw = await self._request_json(
                inp.provider,
                "POST",
                "/rest/api/3/issue",
                json={
                    "fields": {
                        "project": {"key": repo},
                        "summary": inp.title,
                        "description": inp.description,
                        "labels": inp.labels,
                    }
                },
            )
        return self._to_item(inp.provider, raw, repo)


# --- Notification clients ---------------------------------------------------
class MockNotificationClient:
    def __init__(self) -> None:
        self.sent: list[SendNotificationInput] = []
        self._counter = itertools.count(1)

    async def send(self, inp: SendNotificationInput) -> str:
        self.sent.append(inp)
        return f"mock-{inp.channel.value}-{next(self._counter)}"


class HttpNotificationClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._s = settings
        self._transport = transport
        self._client = client

    async def _post(
        self, url: str, json: dict[str, Any], source: str, headers: dict[str, str] | None = None
    ) -> dict[str, Any]:
        async def _once() -> dict[str, Any]:
            try:
                if self._client is not None:
                    resp = await self._client.post(url, json=json, headers=headers or {})
                else:
                    async with httpx.AsyncClient(
                        transport=self._transport, timeout=self._s.request_timeout_seconds
                    ) as client:
                        resp = await client.post(url, json=json, headers=headers or {})
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                if isinstance(exc, httpx.TimeoutException):
                    raise TransientError(
                        "upstream request timed out", source=source, error_code=ErrorCode.TIMEOUT
                    ) from exc
                raise TransientError(
                    f"network error: {exc.__class__.__name__}", source=source
                ) from exc
            if resp.status_code >= 400:
                raise map_http_status(resp.status_code, source)
            return resp.json() if resp.content else {}

        return await call_with_retries(
            _once, source=source, max_retries=self._s.max_retries, initial_wait=0.05
        )

    async def send(self, inp: SendNotificationInput) -> str:
        if inp.channel == NotificationChannel.SLACK:
            url = self._s.slack_webhook_url.get_secret_value()
            if not url:
                raise ToolError(
                    ErrorCode.AUTH_FAILED,
                    "SLACK_WEBHOOK_URL is not configured",
                    retryable=False,
                    source="slack-client",
                )
            raw = await self._post(
                url, {"channel": inp.recipient, "text": inp.message}, source="slack-client"
            )
            return str(raw.get("ts", "slack-ok"))
        url = self._s.email_api_url
        if not url:
            raise ToolError(
                ErrorCode.AUTH_FAILED,
                "EMAIL_API_URL is not configured",
                retryable=False,
                source="email-client",
            )
        raw = await self._post(
            url,
            {"to": inp.recipient, "subject": inp.subject or "", "message": inp.message},
            source="email-client",
        )
        return str(raw.get("id", "email-ok"))


def get_issue_client(settings: Settings, **kw: Any) -> IssueClient:
    return MockIssueClient() if settings.mock_mode and not kw else HttpIssueClient(settings, **kw)


def get_notification_client(settings: Settings, **kw: Any) -> NotificationClient:
    return (
        MockNotificationClient()
        if settings.mock_mode and not kw
        else HttpNotificationClient(settings, **kw)
    )
