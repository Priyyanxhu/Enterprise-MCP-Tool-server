from __future__ import annotations

import pytest

from mcp_wrapper.clients import MockNotificationClient
from mcp_wrapper.resilience import ToolError
from mcp_wrapper.schemas import SendNotificationInput
from mcp_wrapper.tools.notifications import NotificationTool


@pytest.fixture
def tool():
    client = MockNotificationClient()
    return NotificationTool(client), client


async def test_send_slack_and_email(tool):
    t, client = tool
    a = await t.send(SendNotificationInput(channel="slack", recipient="#general", message="hi"))
    b = await t.send(
        SendNotificationInput(channel="email", recipient="a@example.com", message="hi", subject="s")
    )
    assert a.ok and b.ok and len(client.sent) == 2


async def test_dry_run_does_not_send(tool):
    t, client = tool
    out = await t.send(
        SendNotificationInput(channel="slack", recipient="#general", message="hi", dry_run=True)
    )
    assert out.dry_run is True and client.sent == []


async def test_idempotency_replay_sends_once(tool):
    t, client = tool
    inp = SendNotificationInput(
        channel="slack", recipient="#general", message="hi", idempotency_key="key-123"
    )
    first = await t.send(inp)
    second = await t.send(inp)
    assert len(client.sent) == 1
    assert second.idempotent_replay is True and second.message_id == first.message_id


async def test_idempotency_conflict_on_different_payload(tool):
    t, client = tool
    await t.send(
        SendNotificationInput(
            channel="slack", recipient="#general", message="one", idempotency_key="dup"
        )
    )
    with pytest.raises(ToolError) as ei:
        await t.send(
            SendNotificationInput(
                channel="slack", recipient="#general", message="two", idempotency_key="dup"
            )
        )
    assert ei.value.error_code == "IDEMPOTENCY_CONFLICT" and ei.value.retryable is False
    assert len(client.sent) == 1


async def test_distinct_keys_send_separately(tool):
    t, client = tool
    for key in ("k1", "k2"):
        await t.send(
            SendNotificationInput(
                channel="slack", recipient="#general", message="hi", idempotency_key=key
            )
        )
    assert len(client.sent) == 2
