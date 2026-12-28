"""MCP server entry point (FastMCP) registering the three enterprise tools.

Handlers in :class:`ToolHandlers` are transport-independent plain async
functions (unit-testable without an MCP runtime). ``create_server`` binds
them to FastMCP tools. Every handler returns the success model's JSON dump
or a structured :class:`ErrorEnvelope` -- never a raw traceback/secret.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import ValidationError

from mcp_wrapper.config import Settings, get_settings
from mcp_wrapper.resilience import ToolError, to_error_envelope
from mcp_wrapper.schemas import (
    CreateIssueInput,
    DatabaseQueryInput,
    GetIssueInput,
    IssueProvider,
    NotificationChannel,
    SearchIssuesInput,
    SendNotificationInput,
)
from mcp_wrapper.tools.database import DatabaseTool
from mcp_wrapper.tools.issues import IssueTool
from mcp_wrapper.tools.notifications import NotificationTool

logger = logging.getLogger("mcp_wrapper.server")


class ToolHandlers:
    """Plain async handlers: typed inputs -> ``dict`` success or error envelope."""

    def __init__(
        self,
        issue_tool: IssueTool | None = None,
        database_tool: DatabaseTool | None = None,
        notification_tool: NotificationTool | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.issues = issue_tool or IssueTool.from_settings(self.settings)
        self.database = database_tool or DatabaseTool.from_settings(self.settings)
        self.notifications = notification_tool or NotificationTool.from_settings(self.settings)

    async def search_issues(
        self,
        provider: str,
        query: str = "",
        max_results: int = 20,
        project_repository: str | None = None,
    ) -> dict[str, Any]:
        try:
            out = await self.issues.search(
                SearchIssuesInput(
                    provider=IssueProvider(provider),
                    query=query,
                    max_results=max_results,
                    project_repository=project_repository,
                )
            )
            return out.model_dump(mode="json")
        except (ToolError, ValidationError, ValueError) as exc:
            return self._envelope(exc, "issues")

    async def get_issue(
        self, provider: str, issue_id: str, project_repository: str | None = None
    ) -> dict[str, Any]:
        try:
            out = await self.issues.get(
                GetIssueInput(
                    provider=IssueProvider(provider),
                    issue_id=issue_id,
                    project_repository=project_repository,
                )
            )
            return out.model_dump(mode="json")
        except (ToolError, ValidationError, ValueError) as exc:
            return self._envelope(exc, "issues")

    async def create_issue(
        self,
        provider: str,
        title: str,
        description: str = "",
        labels: list[str] | None = None,
        assignee: str | None = None,
        project_repository: str | None = None,
    ) -> dict[str, Any]:
        try:
            out = await self.issues.create(
                CreateIssueInput(
                    provider=IssueProvider(provider),
                    title=title,
                    description=description,
                    labels=labels or [],
                    assignee=assignee,
                    project_repository=project_repository,
                )
            )
            return out.model_dump(mode="json")
        except (ToolError, ValidationError, ValueError) as exc:
            return self._envelope(exc, "issues")

    async def run_sql_query(self, query: str, max_rows: int = 100) -> dict[str, Any]:
        try:
            out = await self.database.run_query(DatabaseQueryInput(query=query, max_rows=max_rows))
            return out.model_dump(mode="json")
        except (ToolError, ValidationError, ValueError) as exc:
            return self._envelope(exc, "database")

    async def send_notification(
        self,
        channel: str,
        recipient: str,
        message: str,
        subject: str | None = None,
        idempotency_key: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        try:
            out = await self.notifications.send(
                SendNotificationInput(
                    channel=NotificationChannel(channel),
                    recipient=recipient,
                    message=message,
                    subject=subject,
                    idempotency_key=idempotency_key,
                    dry_run=dry_run,
                )
            )
            return out.model_dump(mode="json")
        except (ToolError, ValidationError, ValueError) as exc:
            return self._envelope(exc, "notifications")

    @staticmethod
    def _envelope(exc: BaseException, source: str) -> dict[str, Any]:
        # ErrorCode values raised as ValueError (bad enum from MCP client) -> validation.
        if isinstance(exc, ValueError) and not isinstance(exc, (ToolError, ValidationError)):
            from mcp_wrapper.resilience import ErrorCode

            return (
                ToolError(ErrorCode.VALIDATION_ERROR, str(exc), retryable=False, source=source)
                .to_envelope()
                .model_dump(mode="json")
            )
        envelope = (
            exc.to_envelope() if isinstance(exc, ToolError) else to_error_envelope(exc, source)
        )
        logger.warning("tool error source=%s code=%s", envelope.source, envelope.error_code)
        return envelope.model_dump(mode="json")


def create_server(settings: Settings | None = None, handlers: ToolHandlers | None = None) -> Any:
    """Build the FastMCP server with all five tools registered."""
    # Import here so importing handlers/tests doesn't require the MCP runtime extras.
    # mcp 2.x renamed FastMCP -> MCPServer; support both SDK majors.
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[attr-defined]
    except ImportError:  # mcp >= 2
        from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore[attr-defined]

    h = handlers or ToolHandlers(settings=settings)
    mcp: Any = FastMCP("enterprise-mcp-tool-wrapper")

    @mcp.tool()
    async def search_issues(
        provider: str, query: str = "", max_results: int = 20, project_repository: str | None = None
    ) -> dict[str, Any]:
        """Search Jira/GitHub issues. provider: 'jira' | 'github'."""
        return await h.search_issues(provider, query, max_results, project_repository)

    @mcp.tool()
    async def get_issue(
        provider: str, issue_id: str, project_repository: str | None = None
    ) -> dict[str, Any]:
        """Fetch one Jira/GitHub issue by id/key (e.g. 'DEMO-1' or '42')."""
        return await h.get_issue(provider, issue_id, project_repository)

    @mcp.tool()
    async def create_issue(
        provider: str,
        title: str,
        description: str = "",
        labels: list[str] | None = None,
        assignee: str | None = None,
        project_repository: str | None = None,
    ) -> dict[str, Any]:
        """Create a Jira/GitHub issue."""
        return await h.create_issue(
            provider, title, description, labels, assignee, project_repository
        )

    @mcp.tool()
    async def run_sql_query(query: str, max_rows: int = 100) -> dict[str, Any]:
        """Run a read-only SELECT/WITH query against the internal SQLite DB."""
        return await h.run_sql_query(query, max_rows)

    @mcp.tool()
    async def send_notification(
        channel: str,
        recipient: str,
        message: str,
        subject: str | None = None,
        idempotency_key: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Send a Slack/email notification (dry_run validates without sending)."""
        return await h.send_notification(
            channel, recipient, message, subject, idempotency_key, dry_run
        )

    return mcp


def main() -> None:
    logging.basicConfig(level=get_settings().log_level)
    create_server().run()


if __name__ == "__main__":
    main()
