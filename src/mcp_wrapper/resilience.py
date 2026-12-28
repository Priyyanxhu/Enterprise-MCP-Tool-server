"""Retry policy (Tenacity) + structured, secret-safe error envelopes."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from enum import StrEnum
from functools import wraps
from typing import Any, ParamSpec, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

P = ParamSpec("P")
R = TypeVar("R")

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)(token\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)(password\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)(authorization\s*[:=]\s*)[^\s,;]+"),
)


def redact_secrets(text: str) -> str:
    """Strip credentials that might appear in upstream error messages."""
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(r"\1[REDACTED]", redacted)
    return redacted[:500]


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    AUTH_FAILED = "AUTH_FAILED"
    FORBIDDEN_QUERY = "FORBIDDEN_QUERY"
    NOT_FOUND = "NOT_FOUND"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    INTERNAL_ERROR = "INTERNAL_ERROR"


class ToolError(Exception):
    """Domain error carrying the fields of the public error envelope."""

    def __init__(
        self,
        error_code: ErrorCode | str,
        message: str,
        retryable: bool = False,
        source: str = "tool",
    ) -> None:
        self.error_code = error_code.value if isinstance(error_code, ErrorCode) else str(error_code)
        self.message = redact_secrets(message)
        self.retryable = retryable
        self.source = source
        super().__init__(self.message)

    def to_envelope(self) -> ErrorEnvelope:
        return ErrorEnvelope(
            error_code=self.error_code,
            message=self.message,
            retryable=self.retryable,
            source=self.source,
        )


class TransientError(ToolError):
    """Retryable upstream failure (429 / 5xx / timeout). Retried by Tenacity."""

    def __init__(
        self,
        message: str,
        source: str = "upstream",
        *,
        error_code: ErrorCode = ErrorCode.UPSTREAM_ERROR,
    ) -> None:
        super().__init__(error_code, message, retryable=True, source=source)


class ErrorEnvelope(BaseModel):
    """The only error shape MCP clients ever see. No stack traces/secrets."""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(default=False)
    error_code: str
    message: str
    retryable: bool
    source: str


def is_retryable_status(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code < 600


def map_http_status(status_code: int, source: str, detail: str = "") -> ToolError:
    suffix = f": {detail}" if detail else ""
    if status_code in (401, 403):
        return ToolError(
            ErrorCode.AUTH_FAILED,
            f"authentication failed (HTTP {status_code}){suffix}",
            retryable=False,
            source=source,
        )
    if status_code == 404:
        return ToolError(
            ErrorCode.NOT_FOUND,
            f"resource not found (HTTP 404){suffix}",
            retryable=False,
            source=source,
        )
    if status_code == 429:
        return TransientError(
            f"rate limited (HTTP 429){suffix}", source=source, error_code=ErrorCode.RATE_LIMITED
        )
    if 400 <= status_code < 500:
        return ToolError(
            ErrorCode.UPSTREAM_ERROR,
            f"upstream client error (HTTP {status_code}){suffix}",
            retryable=False,
            source=source,
        )
    if is_retryable_status(status_code):
        return TransientError(f"upstream error (HTTP {status_code}){suffix}", source=source)
    return ToolError(
        ErrorCode.UPSTREAM_ERROR,
        f"upstream error (HTTP {status_code}){suffix}",
        retryable=False,
        source=source,
    )


def map_httpx_error(exc: BaseException, source: str) -> ToolError:
    if isinstance(exc, ToolError):
        return exc
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return TransientError(
            "upstream request timed out", source=source, error_code=ErrorCode.TIMEOUT
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return map_http_status(exc.response.status_code, source)
    if isinstance(exc, httpx.HTTPError):
        return TransientError(
            redact_secrets(f"network error: {exc.__class__.__name__}"), source=source
        )
    if isinstance(exc, ValidationError):
        errors: list[dict[str, Any]] = [dict(e) for e in exc.errors(include_url=False)]
        first: dict[str, Any] = errors[0] if errors else {}
        loc = ".".join(str(p) for p in first.get("loc", ())) or "input"
        return ToolError(
            ErrorCode.VALIDATION_ERROR,
            f"validation failed at {loc}: {first.get('msg', 'invalid')}",
            retryable=False,
            source=source,
        )
    return ToolError(ErrorCode.INTERNAL_ERROR, "internal error", retryable=False, source=source)


def to_error_envelope(exc: BaseException, source: str) -> ErrorEnvelope:
    return (
        map_httpx_error(exc, source).to_envelope()
        if not isinstance(exc, ToolError)
        else exc.to_envelope()
    )


async def call_with_retries(
    factory: Callable[[], Awaitable[R]],
    *,
    source: str = "upstream",
    max_retries: int = 3,
    initial_wait: float = 0.1,
    max_wait: float = 2.0,
) -> R:
    """Run ``factory`` retrying :class:`TransientError` up to ``max_retries`` times.

    Total attempts = 1 + max_retries, exponential backoff with jitter.
    httpx transient errors raised by ``factory`` are mapped to TransientError.
    """
    async for attempt in AsyncRetrying(
        retry=retry_if_exception_type(TransientError),
        wait=wait_exponential_jitter(initial=initial_wait, max=max_wait, exp_base=2),
        stop=stop_after_attempt(1 + max_retries),
        reraise=True,
    ):
        with attempt:
            try:
                return await factory()
            except ToolError:
                raise
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                raise map_httpx_error(exc, source) from exc
    raise AssertionError("unreachable")  # pragma: no cover


def with_retries(
    source: str = "upstream", max_retries: int = 3, **wait_kw: Any
) -> Callable[..., Any]:
    """Decorator form of :func:`call_with_retries` for async methods/functions."""

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            return await call_with_retries(
                lambda: func(*args, **kwargs), source=source, max_retries=max_retries, **wait_kw
            )

        return wrapper

    return decorator


def handle_errors(source: str) -> Callable[..., Any]:
    """Decorator converting any failure to an :class:`ErrorEnvelope` (never raises)."""

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[Any]]:
        @wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
            try:
                return await func(*args, **kwargs)
            except BaseException as exc:  # envelope is the contract; swallow details
                if isinstance(exc, ToolError):
                    return exc.to_envelope()
                return to_error_envelope(exc, source)

        return wrapper

    return decorator


def _before_sleep(_state: RetryCallState) -> None:
    return None
