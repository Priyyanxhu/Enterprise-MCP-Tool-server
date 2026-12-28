from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from mcp_wrapper.auth import ApiKeyProvider, OAuth2TokenManager
from mcp_wrapper.resilience import ErrorCode, ToolError


async def test_expired_token_triggers_refresh_mock_mode(settings):
    mgr = OAuth2TokenManager(settings)
    token = await mgr.get_valid_token()
    assert token == "mock-access-token"
    assert mgr.expires_at is not None and mgr.expires_at > datetime.now(UTC)


async def test_token_within_margin_is_treated_expired(settings):
    now = datetime.now(UTC)
    mgr = OAuth2TokenManager(settings, now_fn=lambda: now)
    mgr._access_token = "stale"  # noqa: SLF001 - white-box expiry test
    mgr._expires_at = now + timedelta(seconds=10)  # inside 30s margin
    assert mgr.is_expired()
    assert await mgr.get_valid_token() == "mock-access-token"


async def test_oauth_refresh_via_token_endpoint(real_settings):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={"access_token": "fresh-token", "expires_in": 3600})

    mgr = OAuth2TokenManager(real_settings, transport=httpx.MockTransport(handler))
    assert await mgr.get_valid_token() == "fresh-token"
    assert "grant_type=client_credentials" not in seen["body"] or "client_id" in seen["body"]


async def test_oauth_refresh_401_is_non_retryable(real_settings):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_client"})

    mgr = OAuth2TokenManager(real_settings, transport=httpx.MockTransport(handler))
    with pytest.raises(ToolError) as ei:
        await mgr.refresh()
    assert ei.value.error_code == ErrorCode.AUTH_FAILED
    assert ei.value.retryable is False
    assert "Bearer" not in ei.value.message  # no secret/token leakage


def test_api_key_missing_real_mode_is_non_retryable(settings):
    provider = ApiKeyProvider("", mock_mode=False)
    with pytest.raises(ToolError) as ei:
        provider.get_headers()
    assert ei.value.error_code == ErrorCode.AUTH_FAILED
    assert ei.value.retryable is False


def test_api_key_header_and_mock_fallback(settings):
    assert ApiKeyProvider("sekret").get_headers() == {"Authorization": "Bearer sekret"}
    assert ApiKeyProvider("", mock_mode=True).get_headers() == {
        "Authorization": "Bearer mock-api-key"
    }


async def test_api_key_auth_failure_envelope(settings):
    provider = ApiKeyProvider("", mock_mode=False)
    try:
        provider.get_headers()
        pytest.fail("expected ToolError")
    except ToolError as exc:
        env = exc.to_envelope().model_dump(mode="json")
    assert env == {
        "ok": False,
        "error_code": "AUTH_FAILED",
        "message": "API key is not configured",
        "retryable": False,
        "source": "auth",
    }
