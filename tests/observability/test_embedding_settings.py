"""Tests for EmbeddingSettings env loading, substrate resolution, and wiring.

Covers the config slice of Fleet Standardisation §3.2:

- ``EmbeddingSettings`` reads ``ONEIRIC__EMBEDDINGS__*`` from the environment.
- The substrate's ``embedding__*`` knobs resolve into the chain settings and
  drive the ``EmbeddingService`` (leg selection, model, endpoint, timeout,
  normalization, batch size).
"""

from __future__ import annotations

import json
import os

import httpx2 as httpx
import numpy as np
import pytest

from oneiric.core.lifecycle import LifecycleError
from oneiric.core.substrate_settings import SubstrateSettings
from oneiric.observability.embedding_contract import FLEET_EMBEDDING_DIM
from oneiric.observability.embedding_settings import EmbeddingSettings
from oneiric.observability.embeddings import EmbeddingService

_ENV_PREFIX = "ONEIRIC__EMBEDDINGS__"


@pytest.fixture(autouse=True)
def _clean_embedding_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIX):
            monkeypatch.delenv(key, raising=False)


def _install_mock_client(monkeypatch, handler) -> None:
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def factory(timeout=None, **kwargs):
        return original(transport=transport, timeout=timeout, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


# ---------------------------------------------------------------------------
# Environment loading
# ---------------------------------------------------------------------------


def test_embedding_settings_reads_flat_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI_API_KEY", "sk-env")
    monkeypatch.setenv(f"{_ENV_PREFIX}LLAMA_CPP_BASE_URL", "http://127.0.0.1:9001")
    monkeypatch.setenv(f"{_ENV_PREFIX}BACKEND", "openai_direct")
    monkeypatch.setenv(f"{_ENV_PREFIX}NORMALIZE", "false")

    settings = EmbeddingSettings()

    assert settings.openai_api_key == "sk-env"
    assert settings.llama_cpp_base_url == "http://127.0.0.1:9001"
    assert settings.backend == "openai_direct"
    assert settings.normalize is False


def test_embedding_settings_explicit_kwargs_beat_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI_MODEL", "env-model")
    settings = EmbeddingSettings(openai_model="kw-model")
    assert settings.openai_model == "kw-model"


def test_embedding_settings_from_env_accepts_nested_spelling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(f"{_ENV_PREFIX}LLAMA_CPP__BASE_URL", "http://nested:8081")
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI__TIMEOUT_SECONDS", "12.5")

    settings = EmbeddingSettings.from_env()

    assert settings.llama_cpp_base_url == "http://nested:8081"
    assert settings.openai_timeout_seconds == 12.5


def test_embedding_settings_ignores_unrelated_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EMBEDDING_API_KEY", "sk-other-family")
    monkeypatch.setenv(f"{_ENV_PREFIX}NOT_A_FIELD", "ignored")

    settings = EmbeddingSettings()

    assert settings.openai_api_key is None


def test_embedding_settings_accepts_fractional_timeout() -> None:
    settings = EmbeddingSettings(llama_cpp_timeout_seconds=2.5)
    assert settings.llama_cpp_timeout_seconds == 2.5


def test_embedding_settings_reads_capability_and_llama_key_env_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI_NATIVE_WIDTH", "1536")
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI_WIDTH_PARAMETER", "output_dimension")
    monkeypatch.setenv(f"{_ENV_PREFIX}OPENAI_SUPPORTS_SERVER_TRUNCATION", "false")
    monkeypatch.setenv(f"{_ENV_PREFIX}LLAMA_CPP_API_KEY", "local-key")

    settings = EmbeddingSettings.from_env()

    assert settings.openai_native_width == 1536
    assert settings.openai_width_parameter == "output_dimension"
    assert settings.openai_supports_server_truncation is False
    assert settings.llama_cpp_api_key == "local-key"


# ---------------------------------------------------------------------------
# Substrate embedding__* resolution
# ---------------------------------------------------------------------------


def test_from_substrate_defaults() -> None:
    settings = EmbeddingSettings.from_substrate(SubstrateSettings())

    assert settings.backend == "llama_cpp"
    assert settings.llama_cpp_model == "nomic-embed-text"
    assert settings.llama_cpp_timeout_seconds == 30.0
    assert settings.batch_size == 32
    assert settings.normalize is True
    assert settings.dimension == FLEET_EMBEDDING_DIM


def test_from_substrate_maps_llama_cpp_knobs() -> None:
    substrate = SubstrateSettings(
        embedding__backend="llama_cpp",
        embedding__model="custom-local",
        embedding__dim=FLEET_EMBEDDING_DIM,
        embedding__normalize=False,
        embedding__batch_size=7,
        embedding__timeout_seconds=12.5,
        embedding__endpoint_url="http://127.0.0.1:9999",
    )

    settings = EmbeddingSettings.from_substrate(substrate)

    assert settings.backend == "llama_cpp"
    assert settings.llama_cpp_model == "custom-local"
    assert settings.llama_cpp_base_url == "http://127.0.0.1:9999"
    assert settings.llama_cpp_timeout_seconds == 12.5
    assert settings.normalize is False
    assert settings.batch_size == 7


def test_from_substrate_maps_openai_direct_knobs() -> None:
    substrate = SubstrateSettings(
        embedding__backend="openai_direct",
        embedding__model="text-embedding-3-large",
        embedding__endpoint_url="https://api.openai.com/v1",
        embedding__timeout_seconds=45.0,
    )

    settings = EmbeddingSettings.from_substrate(substrate)

    assert settings.backend == "openai_direct"
    assert settings.openai_model == "text-embedding-3-large"
    assert settings.openai_base_url == "https://api.openai.com/v1"
    assert settings.openai_timeout_seconds == 45.0


def test_from_substrate_maps_minimax_knobs() -> None:
    minimax = EmbeddingSettings.from_substrate(
        SubstrateSettings(
            embedding__backend="minimax",
            embedding__model="embo-01",
            embedding__endpoint_url="https://api.minimax.chat/v1",
            embedding__timeout_seconds=20.0,
        )
    )
    assert minimax.backend == "minimax"
    assert minimax.minimax_model == "embo-01"
    assert minimax.minimax_base_url == "https://api.minimax.chat/v1"
    assert minimax.minimax_timeout_seconds == 20.0


def test_from_substrate_maps_voyage_knobs() -> None:
    voyage = EmbeddingSettings.from_substrate(
        SubstrateSettings(
            embedding__backend="voyage",
            embedding__model="voyage-4-lite",
            embedding__endpoint_url="https://api.voyageai.com/v1",
            embedding__timeout_seconds=25.0,
        )
    )
    assert voyage.backend == "voyage"
    assert voyage.voyage_model == "voyage-4-lite"
    assert voyage.voyage_base_url == "https://api.voyageai.com/v1"
    assert voyage.voyage_timeout_seconds == 25.0


def test_voyage_leg_config_uses_output_dimension_and_skips_models_probe() -> None:
    settings = EmbeddingSettings(voyage_api_key="pa-test", voyage_model="voyage-4")

    config = settings.voyage_leg_config()

    assert config.base_url == "https://api.voyageai.com/v1"
    assert config.base_url_convention == "sdk"
    assert config.model == "voyage-4"
    assert config.dimensions == FLEET_EMBEDDING_DIM
    assert config.native_width == 1024
    assert config.width_parameter == "output_dimension"
    assert config.has_models_endpoint is False
    assert config.api_key is not None
    assert config.api_key.get_secret_value() == "pa-test"
    assert config.embeddings_url() == "https://api.voyageai.com/v1/embeddings"
    # Target matches the declared native width, so the width field is omitted.
    assert config.request_body(["a"]) == {"model": "voyage-4", "input": ["a"]}


def test_voyage_settings_read_flat_and_nested_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(f"{_ENV_PREFIX}VOYAGE_API_KEY", "pa-env")
    monkeypatch.setenv(f"{_ENV_PREFIX}VOYAGE__MODEL", "voyage-4-large")
    monkeypatch.setenv(f"{_ENV_PREFIX}VOYAGE__NATIVE_WIDTH", "1024")

    settings = EmbeddingSettings.from_env()

    assert settings.voyage_api_key == "pa-env"
    assert settings.voyage_model == "voyage-4-large"
    assert settings.voyage_native_width == 1024


def test_voyage_backend_is_selectable() -> None:
    settings = EmbeddingSettings(backend="voyage")
    assert settings.backend == "voyage"
    assert SubstrateSettings(embedding__backend="voyage").embedding__backend == "voyage"


def test_removed_legs_are_not_selectable() -> None:
    """model2vec and mock left the chain; neither settings surface accepts them."""
    for removed in ("model2vec", "mock"):
        with pytest.raises(ValueError):
            SubstrateSettings(embedding__backend=removed)
        with pytest.raises(ValueError):
            EmbeddingSettings(backend=removed)


def test_from_substrate_rejects_non_fleet_width() -> None:
    substrate = SubstrateSettings(embedding__dim=1536, warm__embedding_dim=1536)
    with pytest.raises(ValueError, match="fleet embedding width"):
        EmbeddingSettings.from_substrate(substrate)


def test_openai_compatible_config_defaults_preserve_base_url_conventions() -> None:
    settings = EmbeddingSettings()

    openai_config = settings.openai_compatible_config("openai_direct")
    llama_config = settings.openai_compatible_config("llama_cpp")

    assert openai_config.base_url == "https://api.openai.com/v1"
    assert openai_config.embeddings_url() == "https://api.openai.com/v1/embeddings"
    assert openai_config.api_key is None
    assert llama_config.base_url == "http://localhost:8081"
    assert llama_config.embeddings_url() == "http://localhost:8081/v1/embeddings"
    assert llama_config.api_key is None


def test_openai_compatible_config_rejects_unrequestable_width_capability() -> None:
    settings = EmbeddingSettings(
        openai_native_width=1536,
        openai_supports_server_truncation=False,
        openai_width_parameter=None,
    )

    with pytest.raises(ValueError, match="server-side truncation"):
        settings.openai_compatible_config("openai_direct")


def test_openai_compatible_config_preserves_leg_conventions_and_auth() -> None:
    settings = EmbeddingSettings(
        openai_api_key="sk-test",
        openai_model="cohere/embed-v4",
        openai_base_url="https://api.cohere.ai/compatibility/v1",
        openai_native_width=1536,
        openai_width_parameter="output_dimension",
        llama_cpp_api_key="local-key",
    )

    openai_config = settings.openai_compatible_config("openai_direct")

    assert openai_config.base_url_convention == "sdk"
    assert openai_config.base_url == "https://api.cohere.ai/compatibility/v1"
    assert openai_config.model == "cohere/embed-v4"
    assert openai_config.dimensions == FLEET_EMBEDDING_DIM
    assert openai_config.native_width == 1536
    assert openai_config.width_parameter == "output_dimension"
    assert openai_config.api_key is not None
    assert openai_config.api_key.get_secret_value() == "sk-test"
    assert (
        openai_config.embeddings_url()
        == "https://api.cohere.ai/compatibility/v1/embeddings"
    )

    llama_config = settings.openai_compatible_config("llama_cpp")

    assert llama_config.base_url_convention == "bare_root"
    assert llama_config.base_url == "http://localhost:8081"
    assert llama_config.model == "nomic-embed-text"
    assert llama_config.dimensions is None
    assert llama_config.api_key is not None
    assert llama_config.api_key.get_secret_value() == "local-key"
    assert llama_config.embeddings_url() == "http://localhost:8081/v1/embeddings"
    assert llama_config.models_url() == "http://localhost:8081/v1/models"


# ---------------------------------------------------------------------------
# Backend selection and service wiring
# ---------------------------------------------------------------------------


async def test_backend_selection_probes_only_selected_leg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def openai_probe(self) -> bool:
        calls.append("openai_direct")
        return True

    async def llama_probe(self) -> bool:
        calls.append("llama_cpp")
        return True

    monkeypatch.setattr(EmbeddingService, "_probe_openai", openai_probe)
    monkeypatch.setattr(EmbeddingService, "_probe_llama_cpp", llama_probe)

    service = EmbeddingService(
        settings=EmbeddingSettings(
            backend="llama_cpp",
            openai_api_key="sk-test",
            minimax_enabled=False,
        )
    )
    await service.initialize()

    assert service.backend_name() == "llama_cpp"
    assert calls == ["llama_cpp"]


async def test_selected_backend_failure_does_not_probe_other_legs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def llama_probe(self) -> bool:
        calls.append("llama_cpp")
        return False

    async def minimax_probe(self) -> bool:
        calls.append("minimax")
        return True

    monkeypatch.setattr(EmbeddingService, "_probe_llama_cpp", llama_probe)
    monkeypatch.setattr(EmbeddingService, "_probe_minimax", minimax_probe)

    service = EmbeddingService(settings=EmbeddingSettings(backend="llama_cpp"))
    with pytest.raises(LifecycleError, match="No semantic embedding backend"):
        await service.initialize()

    assert calls == ["llama_cpp"]
    assert service.backend_name() == "uninitialized"


def test_probe_order_contains_only_semantic_legs() -> None:
    service = EmbeddingService()
    assert [name for name, _ in service._probe_order()] == [
        "openai_direct",
        "voyage",
        "llama_cpp",
        "minimax",
    ]


async def test_llama_cpp_leg_sends_bearer_auth_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.headers.get("Authorization") == "Bearer local-key"
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        return httpx.Response(200, content=b'{"data": [{"embedding": [3.0, 4.0]}]}')

    _install_mock_client(monkeypatch, handler)
    service = EmbeddingService(
        settings=EmbeddingSettings(
            backend="llama_cpp",
            llama_cpp_api_key="local-key",
            minimax_enabled=False,
        )
    )
    await service.initialize()

    assert service.backend_name() == "llama_cpp"
    assert [request.method for request in requests] == ["GET", "POST"]
    assert all(
        request.headers.get("Authorization") == "Bearer local-key"
        for request in requests
    )


async def test_from_substrate_llama_cpp_drives_service_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        body = json.loads(request.content)
        assert body["model"] == "custom-local"
        return httpx.Response(200, content=b'{"data": [{"embedding": [3.0, 4.0]}]}')

    _install_mock_client(monkeypatch, handler)
    substrate = SubstrateSettings(
        embedding__backend="llama_cpp",
        embedding__model="custom-local",
        embedding__endpoint_url="http://127.0.0.1:9999",
    )
    service = EmbeddingService(settings=EmbeddingSettings.from_substrate(substrate))
    await service.initialize()

    assert service.backend_name() == "llama_cpp"
    assert str(requests[0].url) == "http://127.0.0.1:9999/v1/models"

    vector = await service.encode("hello")
    assert np.allclose(vector, np.array([0.6, 0.8], dtype=np.float32))


async def test_normalize_false_returns_raw_vector(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_encode(self, texts: list[str]) -> list[np.ndarray]:
        return [np.array([3.0, 4.0], dtype=np.float32) for _ in texts]

    monkeypatch.setattr(EmbeddingService, "_encode_llama_cpp", fake_encode)
    service = EmbeddingService(settings=EmbeddingSettings(normalize=False))
    service._backend = "llama_cpp"

    raw = await service.encode("hello")

    assert np.allclose(raw, np.array([3.0, 4.0], dtype=np.float32))


async def test_batch_size_chunks_encode_batch(monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[list[str]] = []

    async def fake_encode(self, texts: list[str]) -> list[np.ndarray]:
        batches.append(list(texts))
        return [np.array([1.0, 0.0], dtype=np.float32) for _ in texts]

    monkeypatch.setattr(EmbeddingService, "_encode_llama_cpp", fake_encode)
    service = EmbeddingService(settings=EmbeddingSettings(batch_size=2))
    service._backend = "llama_cpp"

    vectors = await service.encode_batch(["a", "b", "c", "d", "e"])

    assert len(vectors) == 5
    assert batches == [["a", "b"], ["c", "d"], ["e"]]


async def test_probe_openai_forwards_batch_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oneiric.adapters.embedding.openai import OpenAIEmbeddingAdapter

    captured: dict[str, int] = {}

    async def fake_init(self) -> None:
        captured["batch_size"] = self._settings.batch_size
        self._last_dimensions = FLEET_EMBEDDING_DIM

    monkeypatch.setattr(OpenAIEmbeddingAdapter, "init", fake_init)
    service = EmbeddingService(
        settings=EmbeddingSettings(openai_api_key="sk-test", batch_size=11)
    )

    assert await service._probe_openai() is True
    assert captured["batch_size"] == 11


async def test_probe_openai_forwards_capability_and_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from oneiric.adapters.embedding.openai import OpenAIEmbeddingAdapter

    captured: dict[str, object] = {}

    async def fake_init(self) -> None:
        captured["model"] = self._settings.model
        captured["base_url"] = self._settings.base_url
        captured["dimensions"] = self._settings.dimensions
        captured["native_width"] = self._settings.native_width
        captured["supports_server_truncation"] = (
            self._settings.supports_server_truncation
        )
        captured["width_parameter"] = self._settings.width_parameter
        captured["api_key"] = (
            self._settings.api_key.get_secret_value()
            if self._settings.api_key
            else None
        )
        self._last_dimensions = FLEET_EMBEDDING_DIM

    monkeypatch.setattr(OpenAIEmbeddingAdapter, "init", fake_init)
    service = EmbeddingService(
        settings=EmbeddingSettings(
            openai_api_key="sk-test",
            openai_model="cohere/embed-v4",
            openai_base_url="https://api.cohere.ai/compatibility/v1",
            openai_native_width=1536,
            openai_width_parameter="output_dimension",
        )
    )

    assert await service._probe_openai() is True
    assert captured == {
        "model": "cohere/embed-v4",
        "base_url": "https://api.cohere.ai/compatibility/v1",
        "dimensions": FLEET_EMBEDDING_DIM,
        "native_width": 1536,
        "supports_server_truncation": True,
        "width_parameter": "output_dimension",
        "api_key": "sk-test",
    }
