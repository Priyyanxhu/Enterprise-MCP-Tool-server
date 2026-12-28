"""Strict Pydantic v2 input/output schemas for every MCP tool."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from mcp_wrapper.resilience import ErrorEnvelope  # re-exported for convenience

__all__ = [
    "CreateIssueInput",
    "CreateIssueOutput",
    "DatabaseQueryInput",
    "DatabaseQueryOutput",
    "ErrorEnvelope",
    "GetIssueInput",
    "IssueItem",
    "IssueOutput",
    "IssueProvider",
    "NotificationChannel",
    "SearchIssuesInput",
    "SearchIssuesOutput",
    "SendNotificationInput",
    "SendNotificationOutput",
]

Strict = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IssueProvider(StrEnum):
    JIRA = "jira"
    GITHUB = "github"


class NotificationChannel(StrEnum):
    SLACK = "slack"
    EMAIL = "email"


class IssueItem(BaseModel):
    model_config = Strict
    id: str
    title: str
    status: str = "open"
    provider: IssueProvider
    url: str = ""
    assignee: str | None = None
    labels: list[str] = Field(default_factory=list)
    created_at: str | None = None
    project_repository: str = ""


# --- Issues ---------------------------------------------------------------
class SearchIssuesInput(BaseModel):
    model_config = Strict
    provider: IssueProvider
    query: str = Field(default="", max_length=500)
    max_results: int = Field(default=20, ge=1, le=100)
    project_repository: str | None = Field(default=None, max_length=200)


class SearchIssuesOutput(BaseModel):
    model_config = Strict
    ok: Literal[True] = True
    provider: IssueProvider
    issues: list[IssueItem]
    count: int


class GetIssueInput(BaseModel):
    model_config = Strict
    provider: IssueProvider
    issue_id: str = Field(min_length=1, max_length=100)
    project_repository: str | None = Field(default=None, max_length=200)


class IssueOutput(BaseModel):
    model_config = Strict
    ok: Literal[True] = True
    issue: IssueItem


class CreateIssueInput(BaseModel):
    model_config = Strict
    provider: IssueProvider
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    labels: list[str] = Field(default_factory=list, max_length=20)
    assignee: str | None = Field(default=None, max_length=200)
    project_repository: str | None = Field(default=None, max_length=200)


class CreateIssueOutput(IssueOutput):
    created: bool = True


# --- Database -------------------------------------------------------------
class DatabaseQueryInput(BaseModel):
    model_config = Strict
    query: str = Field(min_length=1, max_length=5000)
    max_rows: int = Field(default=100, ge=1, le=1000)
    parameters: list[Any] | dict[str, Any] | None = None

    @field_validator("query")
    @classmethod
    def _query_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("query must not be blank")
        return v


class DatabaseQueryOutput(BaseModel):
    model_config = Strict
    ok: Literal[True] = True
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    truncated: bool = False


# --- Notifications --------------------------------------------------------
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SLACK_RE = re.compile(r"^(#[A-Za-z0-9_-]+|@[A-Za-z0-9._-]+|C[A-Z0-9]{6,}|U[A-Z0-9]{6,})$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class SendNotificationInput(BaseModel):
    model_config = Strict
    channel: NotificationChannel
    recipient: str = Field(min_length=1, max_length=254)
    message: str = Field(min_length=1, max_length=5000)
    subject: str | None = Field(default=None, max_length=200)
    idempotency_key: str | None = Field(default=None, max_length=128)
    dry_run: bool = False

    @model_validator(mode="after")
    def _check_recipient(self) -> SendNotificationInput:
        # Slack accepts channels/users/handles; email requires an address.
        if self.channel == NotificationChannel.EMAIL and not _EMAIL_RE.match(self.recipient):
            raise ValueError("recipient must be a valid email address for channel=email")
        if self.channel == NotificationChannel.SLACK and not (
            _EMAIL_RE.match(self.recipient) or _SLACK_RE.match(self.recipient)
        ):
            raise ValueError("recipient must be a Slack channel (#general), user, or email")
        return self

    @field_validator("idempotency_key")
    @classmethod
    def _check_idempotency_key(cls, v: str | None) -> str | None:
        if v is not None and not _IDEMPOTENCY_RE.match(v):
            raise ValueError("idempotency_key must be 1-128 chars of [A-Za-z0-9._:-]")
        return v


class SendNotificationOutput(BaseModel):
    model_config = Strict
    ok: Literal[True] = True
    channel: NotificationChannel
    recipient: str
    message_id: str
    dry_run: bool = False
    idempotent_replay: bool = False
