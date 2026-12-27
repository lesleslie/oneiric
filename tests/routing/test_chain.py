from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from pydantic_ai.capabilities import ModelFallback
from pydantic_ai.exceptions import ModelAPIError, ModelUnavailableError

from oneiric.routing import load_catalogue
from oneiric.routing.chain import provider_chain

_EXPECTED_CHAIN = [
    "minimax-anthropic:DeepSeek-Flash",
    "minimax-anthropic:MiniMax-M3.1-Flash",
    "openai:gpt-6-luna",
]


def _catalogue(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("MINIMAX_API_KEY", "test-minimax")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    return load_catalogue()


def test_chain_never_crosses_surfaces(tmp_path, monkeypatch) -> None:
    chain = provider_chain(_catalogue(tmp_path, monkeypatch))
    assert isinstance(chain, ModelFallback)
    labels = [model.routing_label for model in chain.models]
    assert labels == _EXPECTED_CHAIN
    assert not any(label.startswith("minimax-openai:") for label in labels)
    assert chain.models[0].breaker is chain.models[1].breaker
    assert chain.models[0].breaker is not chain.models[2].breaker


def test_chain_skips_a_provider_without_credentials(tmp_path, monkeypatch) -> None:
    catalogue = _catalogue(tmp_path, monkeypatch)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    chain = provider_chain(catalogue)
    assert [model.routing_label for model in chain.models] == _EXPECTED_CHAIN[:2]


async def test_open_breaker_skips_the_provider_until_a_probe_succeeds(
    tmp_path, monkeypatch
) -> None:
    from pydantic_ai.messages import ModelResponse
    from pydantic_ai.models import ModelRequestParameters

    chain = provider_chain(_catalogue(tmp_path, monkeypatch))
    first = chain.models[0]
    breaker = first.breaker
    params = ModelRequestParameters()
    failing = AsyncMock(side_effect=ModelAPIError(first.model_name, "provider down"))
    monkeypatch.setattr(first.wrapped, "request", failing)

    for _ in range(breaker.failure_threshold):
        with pytest.raises(ModelAPIError):
            await first.request([], None, params)

    assert breaker.is_open
    with pytest.raises(ModelUnavailableError, match="circuit breaker open"):
        await first.request([], None, params)
    assert failing.await_count == breaker.failure_threshold

    breaker._last_failure_time -= breaker.reset_timeout + 1
    assert not breaker.is_open
    response = ModelResponse(parts=[])
    succeeding = AsyncMock(return_value=response)
    monkeypatch.setattr(first.wrapped, "request", succeeding)
    assert await first.request([], None, params) is response
    assert not breaker.is_open
