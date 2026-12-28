"""OAuth2 token manager (expiry + refresh) and API-key header provider."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx

from mcp_wrapper.config import Settings
from mcp_wrapper.resilience import ErrorCode, ToolError


def _utcnow() -> datetime:
    return datetime.now(UTC)


class OAuth2TokenManager:
    """Caches an access token; refreshes when expired / within 30s of expiry.

    In mock mode refresh is local (no network, no credentials needed).
    In real mode it POSTs ``grant_type=refresh_token`` (falling back to
    ``client_credentials``) to ``oauth2_token_url``.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        now_fn: Callable[[], datetime] = _utcnow,
        refresh_margin_seconds: int = 30,
    ) -> None:
        self._settings = settings
        self._transport = transport
        self._now = now_fn
        self._margin = timedelta(seconds=refresh_margin_seconds)
        self._access_token: str = settings.oauth2_access_token.get_secret_value()
        self._expires_at: datetime | None = None
        if self._access_token:
            self._expires_at = self._now() + timedelta(seconds=settings.oauth2_default_expires_in)

    @property
    def expires_at(self) -> datetime | None:
        return self._expires_at

    def is_expired(self) -> bool:
        if not self._access_token or self._expires_at is None:
            return True
        return self._now() >= self._expires_at - self._margin

    async def get_valid_token(self) -> str:
        if self.is_expired():
            await self.refresh()
        return self._access_token

    async def refresh(self) -> str:
        if self._settings.mock_mode:
            self._access_token = "mock-access-token"
            self._expires_at = self._now() + timedelta(hours=1)
            return self._access_token

        refresh_token = self._settings.oauth2_refresh_token.get_secret_value()
        data: dict[str, str] = {
            "client_id": self._settings.oauth2_client_id,
            "client_secret": self._settings.oauth2_client_secret.get_secret_value(),
        }
        if refresh_token:
            data.update(grant_type="refresh_token", refresh_token=refresh_token)
        else:
            data.update(grant_type="client_credentials")
        if self._settings.oauth2_scopes:
            data["scope"] = self._settings.oauth2_scopes

        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=self._settings.request_timeout_seconds,
            ) as client:
                response = await client.post(self._settings.oauth2_token_url, data=data)
        except httpx.HTTPError as exc:
            raise ToolError(
                ErrorCode.AUTH_FAILED, "token refresh request failed", retryable=True, source="auth"
            ) from exc

        if response.status_code in (401, 403):
            raise ToolError(
                ErrorCode.AUTH_FAILED,
                "token refresh rejected (check credentials)",
                retryable=False,
                source="auth",
            )
        if response.status_code >= 400:
            raise ToolError(
                ErrorCode.AUTH_FAILED,
                f"token refresh failed (HTTP {response.status_code})",
                retryable=response.status_code >= 500,
                source="auth",
            )
        payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise ToolError(
                ErrorCode.AUTH_FAILED,
                "token endpoint returned no access_token",
                retryable=False,
                source="auth",
            )
        self._access_token = str(token)
        expires_in = int(payload.get("expires_in", self._settings.oauth2_default_expires_in))
        self._expires_at = self._now() + timedelta(seconds=expires_in)
        return self._access_token

    async def authorization_headers(self) -> dict[str, str]:
        token = await self.get_valid_token()
        return {"Authorization": f"Bearer {token}"}


class ApiKeyProvider:
    """Static API-key header provider. Missing key (real mode) is non-retryable."""

    def __init__(
        self,
        api_key: str,
        *,
        header_name: str = "Authorization",
        scheme: str = "Bearer",
        mock_mode: bool = True,
        source: str = "auth",
    ) -> None:
        self._api_key = api_key
        self._header_name = header_name
        self._scheme = scheme
        self._mock_mode = mock_mode
        self._source = source

    @classmethod
    def from_settings(cls, settings: Settings) -> ApiKeyProvider:
        return cls(
            settings.github_api_token.get_secret_value(),
            mock_mode=settings.mock_mode,
        )

    def get_headers(self) -> dict[str, str]:
        if not self._api_key:
            if self._mock_mode:
                return {"Authorization": "Bearer mock-api-key"}
            raise ToolError(
                ErrorCode.AUTH_FAILED,
                "API key is not configured",
                retryable=False,
                source=self._source,
            )
        if self._scheme:
            return {self._header_name: f"{self._scheme} {self._api_key}"}
        return {self._header_name: self._api_key}

    async def authorization_headers(self) -> dict[str, str]:
        return self.get_headers()
