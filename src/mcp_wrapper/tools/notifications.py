"""Notifications tool: Slack/Email with dry-run and idempotency keys."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass

from mcp_wrapper.clients import NotificationClient, get_notification_client
from mcp_wrapper.config import Settings
from mcp_wrapper.resilience import ErrorCode, ToolError
from mcp_wrapper.schemas import SendNotificationInput, SendNotificationOutput


def _fingerprint(inp: SendNotificationInput) -> str:
    payload = inp.model_dump(mode="json", exclude={"idempotency_key", "dry_run"})
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass
class _Stored:
    fingerprint: str
    output: SendNotificationOutput


class NotificationTool:
    """Idempotency: same key + same payload replays the first result without
    re-sending; same key + different payload is a non-retryable conflict."""

    def __init__(self, client: NotificationClient) -> None:
        self.client = client
        self._store: dict[str, _Stored] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: Settings) -> NotificationTool:
        return cls(get_notification_client(settings))

    async def send(self, inp: SendNotificationInput) -> SendNotificationOutput:
        key = inp.idempotency_key
        fingerprint = _fingerprint(inp)
        if key is not None:
            with self._lock:
                existing = self._store.get(key)
            if existing is not None:
                if existing.fingerprint != fingerprint:
                    raise ToolError(
                        ErrorCode.IDEMPOTENCY_CONFLICT,
                        "idempotency_key already used with a different payload",
                        retryable=False,
                        source="notifications",
                    )
                return existing.output.model_copy(update={"idempotent_replay": True})

        if inp.dry_run:
            return SendNotificationOutput(
                channel=inp.channel,
                recipient=inp.recipient,
                message_id=f"dry-run-{inp.channel.value}",
                dry_run=True,
            )

        message_id = await self.client.send(inp)
        output = SendNotificationOutput(
            channel=inp.channel, recipient=inp.recipient, message_id=message_id
        )
        if key is not None:
            with self._lock:
                self._store[key] = _Stored(fingerprint=fingerprint, output=output)
        return output
