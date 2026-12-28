from __future__ import annotations

import pytest

from mcp_wrapper.config import Settings
from mcp_wrapper.server import ToolHandlers, create_server
from mcp_wrapper.tools.database import DatabaseTool


@pytest.fixture
def handlers(tmp_path):
    settings = Settings(mock_mode=True, database_path=tmp_path / "sample.db")
    return ToolHandlers(settings=settings)


async def test_handlers_happy_paths(handlers):
    assert (await handlers.search_issues("jira", query="login"))["count"] == 1
    assert (await handlers.get_issue("github", "42"))["issue"]["title"]
    created = await handlers.create_issue("jira", "Brand new")
    assert created["ok"] is True and created["created"] is True
    rows = await handlers.run_sql_query("SELECT COUNT(*) AS n FROM projects")
    assert rows["rows"] == [{"n": 3}]
    sent = await handlers.send_notification("slack", "#general", "hello", dry_run=True)
    assert sent["dry_run"] is True


async def test_handlers_return_envelopes_never_raise(handlers):
    cases = [
        await handlers.search_issues("bogus-provider"),
        await handlers.get_issue("jira", "MISSING-1"),
        await handlers.get_issue("jira", ""),  # validation
        await handlers.create_issue("jira", ""),
        await handlers.run_sql_query("DROP TABLE employees"),
        await handlers.run_sql_query("SELECT 1", max_rows=0),
        await handlers.send_notification("email", "bad", "hi"),
        await handlers.send_notification("slack", "#general", "hi", idempotency_key="bad key!"),
    ]
    for env in cases:
        assert env["ok"] is False, env
        assert set(env) == {"ok", "error_code", "message", "retryable", "source"}, env
        assert "Traceback" not in env["message"]


async def test_api_key_failure_via_handler_is_non_retryable(tmp_path):
    """Real-mode GitHub client with no token -> AUTH_FAILED envelope, no leak."""
    settings = Settings(mock_mode=False, database_path=tmp_path / "s.db", github_api_token="")
    handlers = ToolHandlers(settings=settings)
    out = await handlers.search_issues("github")
    assert out["ok"] is False and out["error_code"] == "AUTH_FAILED"
    assert out["retryable"] is False


def test_create_server_registers_all_tools(tmp_path):
    settings = Settings(mock_mode=True, database_path=tmp_path / "sample.db")
    handlers = ToolHandlers(settings=settings, database_tool=DatabaseTool(settings.database_path))
    server = create_server(settings=settings, handlers=handlers)
    tools = server._tool_manager.list_tools()  # FastMCP internal registry
    names = {t.name for t in tools}
    assert names == {
        "search_issues",
        "get_issue",
        "create_issue",
        "run_sql_query",
        "send_notification",
    }
