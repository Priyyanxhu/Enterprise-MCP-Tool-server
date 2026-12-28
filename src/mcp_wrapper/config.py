"""Application settings (Pydantic Settings, env-driven)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Reads env vars / ``.env``. Defaults run fully in mock mode."""

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", case_sensitive=False
    )

    # General
    environment: str = "local"
    log_level: str = "INFO"
    mock_mode: bool = True
    request_timeout_seconds: float = Field(default=10.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)

    # OAuth2 (Jira in real mode)
    oauth2_token_url: str = "https://auth.example.com/oauth/token"
    oauth2_client_id: str = ""
    oauth2_client_secret: SecretStr = SecretStr("")
    oauth2_access_token: SecretStr = SecretStr("")
    oauth2_refresh_token: SecretStr = SecretStr("")
    oauth2_scopes: str = ""
    oauth2_default_expires_in: int = 3600

    # Jira
    jira_base_url: str = "https://example.atlassian.net"
    jira_project_key: str = "DEMO"

    # GitHub
    github_api_base_url: str = "https://api.github.com"
    github_default_repository: str = "owner/repo"
    github_api_token: SecretStr = SecretStr("")

    # Notifications
    slack_webhook_url: SecretStr = SecretStr("")
    slack_api_token: SecretStr = SecretStr("")
    slack_default_channel: str = "#general"
    email_api_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from_address: str = "noreply@example.com"

    # Database
    database_path: Path = Path("data/sample.db")
    database_max_rows: int = Field(default=1000, ge=1, le=10000)

    def secret_value(self, value: SecretStr) -> str:
        """Return a secret's plaintext without leaking it in repr/logs."""
        return value.get_secret_value()


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
