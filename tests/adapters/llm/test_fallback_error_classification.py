"""Tests for provider error classification and jittered backoff in the chain."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from oneiric.adapters.llm._error_classification import (
    ProviderErrorKind,
    classify_provider_error,
    retry_delay,
)
from oneiric.adapters.llm.exceptions import AllProvidersExhaustedError, LLMError
from oneiric.adapters.llm.fallback import FallbackChainAdapter


class _HTTPStatusError(Exception):
    """Stand-in for an SDK exception carrying an HTTP status code."""

    def __init__(self, status_code: int, message: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code


def _wrapped(status_code: int) -> LLMError:
    """Wrap a status-coded failure the way the provider adapter does."""
    try:
        raise _HTTPStatusError(
            status_code,
            f"Error code: {status_code}",
        )
    except _HTTPStatusError as inner:
        inner.args = (f"Provider minimax failed: Error code: {status_code}",)
        try:
            raise LLMError(
                f"Provider minimax failed: Error code: {status_code}"
            ) from None
        except LLMError as outer:
            return outer


def _provider(name: str, *, error: Exception | None = None) -> AsyncMock:
    provider = AsyncMock()
    provider.name = name
    provider.timeout_seconds = 30
    if error is not None:
        provider.execute = AsyncMock(side_effect=error)
    else:
        provider.execute = AsyncMock(
            return_value={
                "content": f"response from {name}",
                "provider": name,
                "model": "test-model",
                "usage": {},
            }
        )
    return provider


class TestClassifyProviderError:
    @pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
    def test_transient_status_codes(self, status: int) -> None:
        assert classify_provider_error(_wrapped(status)) is ProviderErrorKind.TRANSIENT

    @pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
    def test_permanent_status_codes(self, status: int) -> None:
        assert classify_provider_error(_wrapped(status)) is ProviderErrorKind.PERMANENT

    def test_status_code_read_from_cause_attribute(self) -> None:
        inner = _HTTPStatusError(401, "unauthorized")
        try:
            raise LLMError("provider failed") from inner
        except LLMError as outer:
            assert classify_provider_error(outer) is ProviderErrorKind.PERMANENT

    def test_status_code_read_from_message(self) -> None:
        assert (
            classify_provider_error(LLMError("Error code: 401 - unauthorized"))
            is ProviderErrorKind.PERMANENT
        )
        assert (
            classify_provider_error(LLMError("HTTP 503 service unavailable"))
            is ProviderErrorKind.TRANSIENT
        )

    def test_transport_exceptions_are_transient(self) -> None:
        assert (
            classify_provider_error(TimeoutError("timed out"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(ConnectionError("connection reset"))
            is ProviderErrorKind.TRANSIENT
        )

    def test_transport_type_outranks_incidental_status_numbers(self) -> None:
        assert (
            classify_provider_error(TimeoutError("timed out after 400 ms"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(ConnectionError("failed after 404 ms"))
            is ProviderErrorKind.TRANSIENT
        )

    def test_keyword_outranks_incidental_status_numbers(self) -> None:
        assert (
            classify_provider_error(
                LLMError("invalid request: max_tokens 500 exceeds limit")
            )
            is ProviderErrorKind.PERMANENT
        )
        assert (
            classify_provider_error(LLMError("rate limit exceeded (400 requests/min)"))
            is ProviderErrorKind.TRANSIENT
        )

    def test_labelled_or_http_phrased_status_text_is_read(self) -> None:
        assert (
            classify_provider_error(LLMError("status_code=422"))
            is ProviderErrorKind.PERMANENT
        )
        assert (
            classify_provider_error(LLMError("upstream returned HTTP 502"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(LLMError("upstream returned 401 Unauthorized"))
            is ProviderErrorKind.PERMANENT
        )

    def test_labelled_status_outranks_keyword_block(self) -> None:
        assert (
            classify_provider_error(
                LLMError("HTTP 500 internal error: validation failed")
            )
            is ProviderErrorKind.TRANSIENT
        )

    def test_response_status_code_branch(self) -> None:
        class ResponseStatusError(Exception):
            def __init__(self, status_code: int) -> None:
                super().__init__("upstream failure")
                self.response = SimpleNamespace(status_code=status_code)

        assert (
            classify_provider_error(ResponseStatusError(503))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(ResponseStatusError(401))
            is ProviderErrorKind.PERMANENT
        )

    def test_bool_status_code_is_not_treated_as_int(self) -> None:
        class BoolStatusError(Exception):
            def __init__(self) -> None:
                super().__init__("upstream failure")
                self.status_code = True
                self.response = SimpleNamespace(status_code=503)

        # True is an int in Python; it must be ignored so the response
        # status code (or text) is still consulted.
        assert classify_provider_error(BoolStatusError()) is ProviderErrorKind.TRANSIENT

    def test_keyword_matching_is_whole_token(self) -> None:
        assert (
            classify_provider_error(LLMError("authentication service unavailable"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(LLMError("request validation failed"))
            is ProviderErrorKind.PERMANENT
        )

    def test_connection_sdk_class_name_is_transient(self) -> None:
        class APIConnectionError(Exception):
            pass

        assert (
            classify_provider_error(APIConnectionError("network down"))
            is ProviderErrorKind.TRANSIENT
        )

    def test_keywords_classify_messages(self) -> None:
        assert (
            classify_provider_error(LLMError("rate limit exceeded"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(LLMError("Provider returned empty content"))
            is ProviderErrorKind.TRANSIENT
        )
        assert (
            classify_provider_error(LLMError("invalid api key"))
            is ProviderErrorKind.PERMANENT
        )

    def test_unrecognized_error_defaults_to_permanent_by_design(self) -> None:
        """Fail-closed tradeoff: unknown errors do not consume retries."""
        assert classify_provider_error(LLMError("boom")) is ProviderErrorKind.PERMANENT


class TestRetryDelay:
    def test_jitter_stays_within_halved_exponential_bounds(self) -> None:
        for attempt in range(3):
            base = float(2**attempt)
            for _ in range(20):
                delay = retry_delay(attempt)
                assert base / 2 <= delay <= base

    def test_delay_is_capped_at_thirty_seconds(self) -> None:
        for _ in range(20):
            delay = retry_delay(20)
            assert 15.0 <= delay <= 30.0

    def test_huge_attempt_does_not_overflow(self) -> None:
        for attempt in (1024, 2000, 10**6):
            delay = retry_delay(attempt)
            assert 15.0 <= delay <= 30.0

    def test_jitter_varies_across_calls(self) -> None:
        samples = {retry_delay(1) for _ in range(20)}
        assert len(samples) > 1


class TestFallbackChainErrorClassification:
    @pytest.mark.asyncio
    async def test_401_is_not_retried_and_advances_to_next_provider(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("oneiric.adapters.llm.fallback._sleep", fake_sleep)
        primary = _provider("primary", error=_wrapped(401))
        secondary = _provider("secondary")
        chain = FallbackChainAdapter([primary, secondary], max_attempts_per_tier=3)

        result = await chain.execute({"model": "m", "messages": []})

        assert result["provider"] == "secondary"
        assert primary.execute.await_count == 1
        assert secondary.execute.await_count == 1
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_503_is_retried_before_advancing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("oneiric.adapters.llm.fallback._sleep", fake_sleep)
        primary = _provider("primary", error=_wrapped(503))
        secondary = _provider("secondary")
        chain = FallbackChainAdapter([primary, secondary], max_attempts_per_tier=3)

        result = await chain.execute({"model": "m", "messages": []})

        assert result["provider"] == "secondary"
        assert primary.execute.await_count == 3
        assert secondary.execute.await_count == 1
        assert len(sleeps) == 2
        assert 0.5 <= sleeps[0] <= 1.0
        assert 1.0 <= sleeps[1] <= 2.0

    @pytest.mark.asyncio
    async def test_401_only_provider_raises_after_single_attempt(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("oneiric.adapters.llm.fallback._sleep", fake_sleep)
        provider = _provider("only", error=_wrapped(401))
        chain = FallbackChainAdapter([provider], max_attempts_per_tier=3)

        with pytest.raises(AllProvidersExhaustedError):
            await chain.execute({"model": "m", "messages": []})

        assert provider.execute.await_count == 1
        assert sleeps == []

    @pytest.mark.asyncio
    async def test_429_is_retried(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sleeps: list[float] = []

        async def fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        monkeypatch.setattr("oneiric.adapters.llm.fallback._sleep", fake_sleep)
        primary = _provider("primary", error=_wrapped(429))
        secondary = _provider("secondary")
        chain = FallbackChainAdapter([primary, secondary], max_attempts_per_tier=3)

        result: dict[str, Any] = await chain.execute({"model": "m", "messages": []})

        assert result["provider"] == "secondary"
        assert primary.execute.await_count == 3
        assert len(sleeps) == 2
