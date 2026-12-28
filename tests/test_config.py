from __future__ import annotations

from mcp_wrapper.config import Settings


def test_defaults_run_in_mock_mode():
    s = Settings(_env_file=None)
    assert s.mock_mode is True and s.max_retries == 3
    assert s.request_timeout_seconds > 0


def test_env_vars_are_read(monkeypatch):
    monkeypatch.setenv("MOCK_MODE", "false")
    monkeypatch.setenv("MAX_RETRIES", "2")
    monkeypatch.setenv("DATABASE_MAX_ROWS", "50")
    s = Settings(_env_file=None)
    assert s.mock_mode is False and s.max_retries == 2 and s.database_max_rows == 50


def test_secrets_not_in_repr(monkeypatch):
    monkeypatch.setenv("GITHUB_API_TOKEN", "super-secret")
    s = Settings(_env_file=None)
    assert "super-secret" not in repr(s)
