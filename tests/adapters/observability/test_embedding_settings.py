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
import sys
import types

import httpx2 as httpx
import numpy as np
import pytest

from oneiric.adapters.observability.embedding_contract import FLEET_EMBEDDING_DIM
from oneiric.adapters.observability.embedding_settings import EmbeddingSettings
from oneiric.adapters.observability.embeddings import EmbeddingService
from oneiric.core.substrate_settings import SubstrateSettings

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
    assert settings.mock_dimension == FLEET_EMBEDDING_DIM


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


def test_from_substrate_maps_minimax_and_model2vec_knobs() -> None:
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

    model2vec = EmbeddingSettings.from_substrate(
        SubstrateSettings(
            embedding__backend="model2vec",
            embedding__model="minishlab/potion-base-32M",
        )
    )
    assert model2vec.backend == "model2vec"
    assert model2vec.model2vec_model_name == "minishlab/potion-base-32M"


def test_from_substrate_mock_selects_mock() -> None:
    settings = EmbeddingSettings.from_substrate(
        SubstrateSettings(embedding__backend="mock")
    )
    assert settings.backend == "mock"


def test_from_substrate_rejects_non_fleet_width() -> None:
    substrate = SubstrateSettings(embedding__dim=1536, warm__embedding_dim=1536)
    with pytest.raises(ValueError, match="fleet embedding width"):
        EmbeddingSettings.from_substrate(substrate)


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
            model2vec_enabled=False,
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
    await service.initialize()

    assert calls == ["llama_cpp"]
    assert service.backend_name() == "mock"


async def test_backend_mock_skips_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def explode(self) -> bool:
        raise AssertionError("no leg should be probed when backend='mock'")

    for name in (
        "_probe_openai",
        "_probe_llama_cpp",
        "_probe_minimax",
        "_probe_model2vec",
    ):
        monkeypatch.setattr(EmbeddingService, name, explode)

    service = EmbeddingService(settings=EmbeddingSettings(backend="mock"))
    await service.initialize()

    assert service.backend_name() == "mock"
    assert service.dimension() == FLEET_EMBEDDING_DIM
    assert service.is_available() is False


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


def test_model2vec_cache_dir_forwarded(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeStaticModel:
        @classmethod
        def from_pretrained(cls, name: str, **kwargs: object) -> object:
            captured["name"] = name
            captured["kwargs"] = kwargs
            model = types.SimpleNamespace()
            model.encode = lambda texts: np.array(
                [[0.1, 0.2] for _ in texts], dtype=np.float32
            )
            return model

    monkeypatch.setitem(
        sys.modules, "model2vec", types.SimpleNamespace(StaticModel=FakeStaticModel)
    )
    service = EmbeddingService(
        settings=EmbeddingSettings(model2vec_cache_dir="/tmp/m2v-cache")
    )

    results = service._encode_model2vec(["hello"])

    assert len(results) == 1
    assert captured == {
        "name": "minishlab/potion-base-32M",
        "kwargs": {"cache_dir": "/tmp/m2v-cache"},
    }
