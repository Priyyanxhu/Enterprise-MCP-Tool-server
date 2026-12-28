from __future__ import annotations

import httpx
import pytest

from mcp_wrapper.resilience import (
    ErrorCode,
    ToolError,
    TransientError,
    call_with_retries,
    handle_errors,
    map_http_status,
    redact_secrets,
    to_error_envelope,
)


async def test_retries_transient_then_succeeds():
    attempts = {"n": 0}

    async def flaky() -> str:
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TransientError("boom 500", source="up")
        return "ok"

    assert await call_with_retries(flaky, source="up", max_retries=3, initial_wait=0.01) == "ok"
    assert attempts["n"] == 3


async def test_retries_exhausted_after_3_retries():
    attempts = {"n": 0}

    async def always() -> None:
        attempts["n"] += 1
        raise TransientError("still down", source="up")

    with pytest.raises(TransientError):
        await call_with_retries(always, source="up", max_retries=3, initial_wait=0.01)
    assert attempts["n"] == 4  # 1 initial + 3 retries


async def test_non_retryable_not_retried():
    attempts = {"n": 0}

    async def auth_fail() -> None:
        attempts["n"] += 1
        raise ToolError(ErrorCode.AUTH_FAILED, "nope", retryable=False, source="auth")

    with pytest.raises(ToolError):
        await call_with_retries(auth_fail, source="auth", max_retries=3, initial_wait=0.01)
    assert attempts["n"] == 1


async def test_timeout_maps_to_retryable_and_is_retried():
    attempts = {"n": 0}

    async def slow() -> str:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("timed out", request=httpx.Request("GET", "https://x"))
        return "recovered"

    assert await call_with_retries(slow, source="up", initial_wait=0.01) == "recovered"


@pytest.mark.parametrize(
    "status,code,retryable",
    [
        (401, "AUTH_FAILED", False),
        (403, "AUTH_FAILED", False),
        (404, "NOT_FOUND", False),
        (429, "RATE_LIMITED", True),
        (500, "UPSTREAM_ERROR", True),
        (503, "UPSTREAM_ERROR", True),
        (400, "UPSTREAM_ERROR", False),
    ],
)
def test_map_http_status(status, code, retryable):
    err = map_http_status(status, "src")
    assert err.error_code == code and err.retryable is retryable and err.source == "src"


def test_error_envelope_shape_and_no_secret_leak():
    err = ToolError(
        ErrorCode.UPSTREAM_ERROR,
        "Authorization: Bearer super-secret-token-123 failed",
        source="jira",
    )
    env = err.to_envelope().model_dump(mode="json")
    assert env["ok"] is False and set(env) == {"ok", "error_code", "message", "retryable", "source"}
    assert "super-secret-token-123" not in env["message"]
    assert "Traceback" not in env["message"]


def test_redact_secrets():
    out = redact_secrets("api_key=abc123 token: xyz Bearer tok-1 password=hunter2")
    for secret in ("abc123", "xyz", "tok-1", "hunter2"):
        assert secret not in out


async def test_handle_errors_returns_envelope_not_traceback():
    @handle_errors("db")
    async def boom() -> None:
        raise RuntimeError("secret internal detail token=abc")

    env = (await boom()).model_dump(mode="json")
    assert env["ok"] is False and env["error_code"] == "INTERNAL_ERROR"
    assert "abc" not in env["message"]


def test_to_error_envelope_for_validation_error():
    from pydantic import ValidationError

    from mcp_wrapper.schemas import SearchIssuesInput

    try:
        SearchIssuesInput(provider="jira", max_results=999)  # type: ignore[arg-type]
        pytest.fail("expected ValidationError")
    except ValidationError as exc:
        env = to_error_envelope(exc, "issues")
    assert env.error_code == "VALIDATION_ERROR" and env.retryable is False
