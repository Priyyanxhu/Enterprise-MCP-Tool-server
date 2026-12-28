from __future__ import annotations

import pytest
from pydantic import ValidationError

from mcp_wrapper.schemas import (
    CreateIssueInput,
    DatabaseQueryInput,
    IssueProvider,
    NotificationChannel,
    SearchIssuesInput,
    SendNotificationInput,
)


@pytest.mark.parametrize(
    "make",
    [
        lambda: SearchIssuesInput(provider="bogus"),  # type: ignore[arg-type]
        lambda: SearchIssuesInput(provider=IssueProvider.JIRA, max_results=0),
        lambda: SearchIssuesInput(provider=IssueProvider.JIRA, max_results=101),
        lambda: CreateIssueInput(provider=IssueProvider.JIRA, title=""),
        lambda: CreateIssueInput(provider=IssueProvider.JIRA, title="x" * 201),
        lambda: DatabaseQueryInput(query="   "),
        lambda: DatabaseQueryInput(query="SELECT 1", max_rows=0),
        lambda: DatabaseQueryInput(query="SELECT 1", max_rows=1001),
        lambda: SendNotificationInput(
            channel=NotificationChannel.EMAIL, recipient="not-an-email", message="hi"
        ),
        lambda: SendNotificationInput(
            channel=NotificationChannel.SLACK, recipient="not valid!", message="hi"
        ),
        lambda: SendNotificationInput(
            channel=NotificationChannel.SLACK,
            recipient="#general",
            message="hi",
            idempotency_key="bad key!",
        ),
        lambda: SendNotificationInput(
            channel=NotificationChannel.SLACK,
            recipient="#general",
            message="",
        ),
        lambda: SearchIssuesInput(provider=IssueProvider.JIRA, unknown_field=1),  # type: ignore[call-arg]
    ],
)
def test_invalid_inputs_rejected(make):
    with pytest.raises(ValidationError):
        make()


def test_valid_inputs_accepted():
    assert SearchIssuesInput(provider="jira").max_results == 20
    n = SendNotificationInput(
        channel="email", recipient="a@example.com", message="hi", idempotency_key="key-1"
    )
    assert n.recipient == "a@example.com"
    s = SendNotificationInput(channel="slack", recipient="#general", message="hi")
    assert s.dry_run is False
