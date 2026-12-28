from __future__ import annotations

import pytest

from mcp_wrapper.config import Settings


@pytest.fixture
def settings(tmp_path):
    return Settings(mock_mode=True, database_path=tmp_path / "sample.db")


@pytest.fixture
def real_settings(tmp_path):
    return Settings(
        mock_mode=False,
        database_path=tmp_path / "sample.db",
        oauth2_token_url="https://auth.example.com/oauth/token",
        github_api_token="test-token",
    )
