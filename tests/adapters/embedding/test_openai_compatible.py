"""Tests for the provider-agnostic OpenAI-compatible embedding leg."""

from __future__ import annotations

import json
from typing import Any

import httpx2 as httpx
import numpy as np
import pytest
from pydantic import SecretStr

from oneiric.adapters.embedding import (
    OpenAICompatibleHTTPLeg,
    OpenAICompatibleLegConfig,
)


def _config(**overrides: Any) -> OpenAICompatibleLegConfig:
    values: dict[str, Any] = {
        "base_url": "https://api.openai.com/v1",
        "model": "text-embedding-3-large",
        "dimensions": 1024,
    }
    values.update(overrides)
    return OpenAICompatibleLegConfig(**values)


def _install_mock_client(monkeypatch, handler) -> None:
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def factory(timeout=None, **kwargs):
        return original(transport=transport, timeout=timeout, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


# ---------------------------------------------------------------------------
# Base-URL conventions
# ---------------------------------------------------------------------------


def test_sdk_convention_keeps_v1_in_base_url() -> None:
    config = _config(base_url="https://api.openai.com/v1/")

    assert config.base_url_convention == "sdk"
    assert config.embeddings_url() == "https://api.openai.com/v1/embeddings"
    assert config.models_url() == "https://api.openai.com/v1/models"


def test_bare_root_convention_appends_v1() -> None:
    config = _config(
        base_url="http://localhost:8081/",
        model="nomic-embed-text",
        dimensions=None,
        base_url_convention="bare_root",
    )

    assert config.embeddings_url() == "http://localhost:8081/v1/embeddings"
    assert config.models_url() == "http://localhost:8081/v1/models"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def test_auth_headers_only_when_api_key_present() -> None:
    with_key = _config(api_key=SecretStr("sk-test"))
    without_key = _config()
    empty_key = _config(api_key=SecretStr(""))

    assert with_key.headers() == {"Authorization": "Bearer sk-test"}
    assert without_key.headers() == {}
    assert empty_key.headers() == {}


# ---------------------------------------------------------------------------
# Dimensions capability
# ---------------------------------------------------------------------------


def test_request_body_uses_declared_width_parameter_not_model_name() -> None:
    config = _config(
        model="cohere/embed-v4",
        dimensions=1024,
        native_width=1536,
        width_parameter="output_dimension",
    )

    body = config.request_body(["a", "b"])

    assert body == {
        "model": "cohere/embed-v4",
        "input": ["a", "b"],
        "output_dimension": 1024,
    }
    assert "dimensions" not in body


def test_request_body_sends_dimensions_without_model_name_check() -> None:
    config = _config(model="self-hosted-embedder", dimensions=1024)

    body = config.request_body(["a"])

    assert body["dimensions"] == 1024
    assert body["model"] == "self-hosted-embedder"


def test_request_body_omits_width_when_target_matches_native_or_unset() -> None:
    native = _config(
        model="text-embedding-3-large",
        dimensions=1024,
        native_width=1024,
    )
    unset = _config(
        base_url="http://localhost:8081",
        model="nomic-embed-text",
        dimensions=None,
        base_url_convention="bare_root",
    )

    assert "dimensions" not in native.request_body(["a"])
    assert unset.request_body(["a"]) == {
        "model": "nomic-embed-text",
        "input": ["a"],
    }


def test_request_body_omits_encoding_format_unless_configured() -> None:
    default = _config()
    configured = _config(encoding_format="float")

    assert "encoding_format" not in default.request_body(["a"])
    assert configured.request_body(["a"])["encoding_format"] == "float"
    assert (
        configured.request_body(["a"], encoding_format="base64")["encoding_format"]
        == "base64"
    )


def test_config_refuses_unrequestable_width_capability() -> None:
    with pytest.raises(ValueError, match="server-side truncation"):
        _config(
            dimensions=1024,
            native_width=3072,
            supports_server_truncation=False,
            width_parameter=None,
        )

    with pytest.raises(ValueError, match="exceeds declared native_width"):
        _config(dimensions=4096, native_width=3072)

    with pytest.raises(ValueError, match="positive width"):
        _config(dimensions=0)


# ---------------------------------------------------------------------------
# HTTP leg
# ---------------------------------------------------------------------------


async def test_http_leg_probe_uses_bare_root_and_bearer_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers.get("Authorization") == "Bearer local-key"
        if request.url.path == "/v1/models":
            return httpx.Response(200, content=b'{"data": []}')
        assert request.url.path == "/v1/embeddings"
        body = json.loads(request.content)
        assert body == {"model": "nomic-embed-text", "input": ["probe"]}
        return httpx.Response(
            200, content=b'{"data": [{"embedding": [0.1, 0.2, 0.3]}]}'
        )

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="http://localhost:8081",
        model="nomic-embed-text",
        dimensions=None,
        api_key=SecretStr("local-key"),
        base_url_convention="bare_root",
    )

    vector = await OpenAICompatibleHTTPLeg(config, timeout=5.0).probe()

    assert isinstance(vector, np.ndarray)
    assert vector.dtype == np.float32
    assert vector.shape == (3,)
    assert [request.method for request in requests] == ["GET", "POST"]


async def test_http_leg_encode_uses_sdk_convention_width_parameter_and_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/embeddings"
        assert request.headers.get("Authorization") == "Bearer sk-test"
        body = json.loads(request.content)
        assert body == {
            "model": "embed-v4",
            "input": ["hello", "world"],
            "output_dimension": 1024,
        }
        return httpx.Response(
            200,
            content=(
                b'{"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}]}'
            ),
        )

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="https://api.example.com/v1",
        model="embed-v4",
        dimensions=1024,
        native_width=1536,
        width_parameter="output_dimension",
        api_key=SecretStr("sk-test"),
    )

    vectors = await OpenAICompatibleHTTPLeg(config, timeout=5.0).encode(
        ["hello", "world"]
    )

    assert len(vectors) == 2
    assert all(vector.shape == (2,) for vector in vectors)


async def test_http_leg_omits_auth_header_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization") is None
        return httpx.Response(200, content=b'{"data": [{"embedding": [0.1, 0.2]}]}')

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="http://localhost:8081",
        model="nomic-embed-text",
        dimensions=None,
        base_url_convention="bare_root",
    )

    vectors = await OpenAICompatibleHTTPLeg(config, timeout=5.0).encode(["hello"])

    assert len(vectors) == 1


async def test_http_leg_probe_returns_none_when_models_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="http://localhost:8081",
        model="nomic-embed-text",
        dimensions=None,
        base_url_convention="bare_root",
    )

    assert await OpenAICompatibleHTTPLeg(config, timeout=5.0).probe() is None


async def test_http_leg_probe_skips_models_endpoint_when_endpoint_lacks_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Voyage has no /models route: the leg probes with the embedding request."""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/v1/embeddings"
        assert request.headers.get("Authorization") == "Bearer pa-test"
        body = json.loads(request.content)
        assert body == {"model": "voyage-4", "input": ["probe"]}
        return httpx.Response(
            200, content=b'{"data": [{"embedding": [0.1, 0.2, 0.3]}]}'
        )

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="https://api.voyageai.com/v1",
        model="voyage-4",
        dimensions=1024,
        native_width=1024,
        width_parameter="output_dimension",
        api_key=SecretStr("pa-test"),
        has_models_endpoint=False,
    )

    vector = await OpenAICompatibleHTTPLeg(config, timeout=5.0).probe()

    assert isinstance(vector, np.ndarray)
    assert vector.shape == (3,)
    assert [request.method for request in requests] == ["POST"]


async def test_http_leg_probe_returns_none_on_transport_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _install_mock_client(monkeypatch, handler)
    config = _config(
        base_url="http://localhost:8081",
        model="nomic-embed-text",
        dimensions=None,
        base_url_convention="bare_root",
    )

    assert await OpenAICompatibleHTTPLeg(config, timeout=5.0).probe() is None
