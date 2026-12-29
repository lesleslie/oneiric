"""Tests for EmbeddingService public behavior + trace-text helpers.

The hybrid chain itself is exercised in
``tests/observability/test_embeddings.py`` and
``tests/observability/test_embedding_settings.py``; this file
focuses on the legacy surface that ``otel_ingester`` and similar
callers depend on:

- ``_build_text_from_trace`` — still part of the public surface
- ``_generate_cache_key`` — still used by ``embed_trace``
- ``embed_trace`` — the high-level API callers use

The semantic chain has no mock fallback: when no leg answers,
``initialize()`` raises and ``embed_trace`` propagates encode failures.

Tests for the removed sentence-transformers internals (``_load_model``,
``_generate_embedding``, ``_embed_cached``) were deleted when the
sentence-transformers backend was replaced by the probe chain —
see ``docs/plans/2026-08-22-hybrid-embeddings-design.md``.
"""

from __future__ import annotations

import os

import httpx2 as httpx
import numpy as np
import pytest

from oneiric.observability.embedding_settings import EmbeddingSettings
from oneiric.observability.embeddings import (
    FLEET_EMBEDDING_DIM,
    FLEET_EMBEDDING_MODEL,
    FLEET_EMBEDDING_SPACE,
    EmbeddingService,
)


@pytest.fixture(autouse=True)
def _clean_embedding_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """EmbeddingSettings now reads ONEIRIC__EMBEDDINGS__* from the environment."""
    for key in list(os.environ):
        if key.startswith("ONEIRIC__EMBEDDINGS__"):
            monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# Test helpers — patch httpx.AsyncClient with MockTransport.
#
# EmbeddingService creates its own httpx.AsyncClient inside every probe/encode
# method (it does not accept a client via __init__). To exercise the network
# paths without making real requests, monkeypatch httpx.AsyncClient so every
# instantiation gets a MockTransport-backed client.
# ---------------------------------------------------------------------------


def _make_async_client_factory(handler):
    """Build a factory that returns AsyncClient instances backed by MockTransport.

    EmbeddingService instantiates ``httpx.AsyncClient(timeout=...)`` directly
    inside each probe/encode method, so we cannot inject a transport via
    __init__. Instead, monkeypatch the module-level ``AsyncClient`` symbol
    with a factory that injects the transport.

    The factory captures the original ``httpx.AsyncClient`` class so its
    own internal ``httpx.AsyncClient(...)`` call does not recurse back
    into the factory (since ``httpx`` is imported once and the closure
    resolves the current attribute at call time).
    """
    original_async_client = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def _factory(timeout=None, **kwargs):
        return original_async_client(
            transport=transport,
            timeout=timeout,
            **kwargs,
        )

    return _factory


def _install_mock_client(monkeypatch, handler) -> None:
    monkeypatch.setattr(httpx, "AsyncClient", _make_async_client_factory(handler))


# ---------------------------------------------------------------------------
# Tests — _build_text_from_trace (kept from old suite)
# ---------------------------------------------------------------------------


def test_build_text_from_trace_full() -> None:
    svc = EmbeddingService()
    text = svc._build_text_from_trace(
        {
            "service": "auth",
            "operation": "login",
            "status": "OK",
            "duration_ms": 42,
            "attributes": {"user": "abc", "method": "POST"},
        }
    )
    assert "auth" in text
    assert "login" in text
    assert "42ms" in text
    assert "user=abc" in text


def test_build_text_from_trace_defaults() -> None:
    svc = EmbeddingService()
    text = svc._build_text_from_trace({})
    assert "unknown" in text


# ---------------------------------------------------------------------------
# Tests — _generate_cache_key (kept from old suite)
# ---------------------------------------------------------------------------


def test_generate_cache_key_consistent() -> None:
    svc = EmbeddingService()
    trace = {"a": 1, "b": 2}
    k1 = svc._generate_cache_key(trace)
    k2 = svc._generate_cache_key(trace)
    assert k1 == k2
    assert isinstance(k1, int)


# ---------------------------------------------------------------------------
# Tests — embed_trace public API
#
# There is no mock fallback. An uninitialised service raises, and a real
# backend keeps the outward contract (returns np.ndarray, handles missing
# trace_id).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_trace_uninitialized_raises_runtime_error() -> None:
    """Without ``await initialize()`` the service refuses to encode."""
    svc = EmbeddingService()
    with pytest.raises(RuntimeError, match="initialize"):
        await svc.embed_trace({"trace_id": "uninitialized-trace"})


@pytest.mark.asyncio
async def test_embed_trace_handles_missing_trace_id(monkeypatch) -> None:
    async def fake_encode(self, texts: list[str]) -> list[np.ndarray]:
        return [np.zeros(FLEET_EMBEDDING_DIM, dtype=np.float32) for _ in texts]

    monkeypatch.setattr(EmbeddingService, "_encode_llama_cpp", fake_encode)
    svc = EmbeddingService()
    svc._backend = "llama_cpp"
    result = await svc.embed_trace({})  # no trace_id key
    assert result.shape == (FLEET_EMBEDDING_DIM,)


# ---------------------------------------------------------------------------
# Tests — observability settings validator (kept from old suite)
# ---------------------------------------------------------------------------


def test_otel_storage_settings_rejects_non_postgresql_scheme() -> None:
    """validate_connection_string raises for non-postgresql:// scheme (line 51 of settings.py)."""
    import pytest

    from oneiric.observability.settings import OTelStorageSettings

    with pytest.raises(ValueError, match="postgresql://"):
        OTelStorageSettings(
            connection_string="mysql://user:pass@host/db"  # betterleaks:allow -- synthetic test input
        )


# ---------------------------------------------------------------------------
# Tests — probe chain (lines 285-490 of embeddings.py)
#
# The probe chain is the EMBEDDING BACKEND DISCOVERY logic. If it silently
# fails, production loses embeddings without warning. Tests below exercise
# each probe leg's success/failure paths and the encode-via-X backends.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# _probe_llama_cpp
# ---------------------------------------------------------------------------


async def test_probe_llama_cpp_disabled_returns_false() -> None:
    """When llama_cpp_enabled is False, the probe short-circuits without HTTP."""
    svc = EmbeddingService(settings=EmbeddingSettings(llama_cpp_enabled=False))
    assert await svc._probe_llama_cpp() is False
    assert svc._backend_dim is None


async def test_probe_llama_cpp_success_sets_backend_dim(monkeypatch) -> None:
    """GET /v1/models returns 200 + a probe-encode succeeds → backend_dim set."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        # Probe-encode call
        if request.url.path.endswith("/v1/embeddings"):
            return httpx.Response(
                200,
                content=b'{"data": [{"embedding": [0.1, 0.2, 0.3]}]}',
            )
        return httpx.Response(404)

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService()
    assert await svc._probe_llama_cpp() is True
    assert svc._backend_dim == 3


async def test_probe_llama_cpp_get_returns_non_200(monkeypatch) -> None:
    """A non-200 response from /v1/models aborts the probe (no second call)."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService()
    assert await svc._probe_llama_cpp() is False
    assert svc._backend_dim is None


async def test_probe_llama_cpp_probe_encode_fails(monkeypatch) -> None:
    """GET /v1/models succeeds but probe-encode returns None → probe fails."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        # Probe-encode fails
        return httpx.Response(500)

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService()
    assert await svc._probe_llama_cpp() is False
    assert svc._backend_dim is None


async def test_probe_llama_cpp_transport_error(monkeypatch) -> None:
    """A transport-level error (httpx.HTTPError) is caught and returns False."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService()
    assert await svc._probe_llama_cpp() is False


# ---------------------------------------------------------------------------
# _probe_minimax
# ---------------------------------------------------------------------------


async def test_probe_minimax_missing_api_key_returns_false() -> None:
    """MiniMax probe requires both api_key AND group_id; missing either → False."""
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key=None, minimax_group_id=None)
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_missing_group_id_returns_false() -> None:
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="key", minimax_group_id=None)
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_disabled_returns_false() -> None:
    svc = EmbeddingService(
        settings=EmbeddingSettings(
            minimax_enabled=False, minimax_api_key="key", minimax_group_id="group"
        )
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_success_sets_backend_dim(monkeypatch) -> None:
    """MiniMax returns base_resp.status_code=0 + non-empty vectors → success."""

    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert request.method == "POST"
        assert request.url.params.get("GroupId") == "test-group"
        assert request.headers.get("Authorization") == "Bearer test-key"
        return httpx.Response(
            200,
            content=b'{"base_resp": {"status_code": 0}, "vectors": [[0.5, 0.6, 0.7, 0.8]]}',
        )

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(
            minimax_api_key="test-key", minimax_group_id="test-group"
        )
    )
    assert await svc._probe_minimax() is True
    assert svc._backend_dim == 4
    assert len(captured) == 1


async def test_probe_minimax_non_zero_status_code(monkeypatch) -> None:
    """API responds 200 but base_resp.status_code != 0 → probe fails."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b'{"base_resp": {"status_code": 401, "msg": "auth failed"}, "vectors": []}',
        )

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="k", minimax_group_id="g")
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_missing_vectors(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"base_resp": {"status_code": 0}}')

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="k", minimax_group_id="g")
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_http_4xx(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, content=b'{"error": "unauthorized"}')

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="k", minimax_group_id="g")
    )
    assert await svc._probe_minimax() is False


async def test_probe_minimax_transport_error(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down")

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="k", minimax_group_id="g")
    )
    assert await svc._probe_minimax() is False


# ---------------------------------------------------------------------------
# _probe_encode_via
# ---------------------------------------------------------------------------


async def test_probe_encode_via_non_200_returns_none(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    # _probe_encode_via takes an existing client as a positional argument, so
    # no module-level AsyncClient patch is needed — build the MockTransport
    # client directly via the factory.
    factory = _make_async_client_factory(handler)
    svc = EmbeddingService()
    client = factory(timeout=5)
    result = await svc._probe_encode_via(
        client, "https://example.com/embed", "model", ["probe"]
    )
    assert result is None


async def test_probe_encode_via_openai_shape_returns_ndarray(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b'{"data": [{"embedding": [0.5, 0.6, 0.7]}]}'
        )

    factory = _make_async_client_factory(handler)
    svc = EmbeddingService()
    client = factory(timeout=5)
    result = await svc._probe_encode_via(
        client, "https://example.com/embed", "model", ["probe"]
    )
    assert isinstance(result, np.ndarray)
    assert result.dtype == np.float32
    assert result.shape == (3,)


async def test_probe_encode_via_invalid_json_returns_none(monkeypatch) -> None:
    """JSON decode error (ValueError) is swallowed → None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not json at all {{")

    factory = _make_async_client_factory(handler)
    svc = EmbeddingService()
    client = factory(timeout=5)
    result = await svc._probe_encode_via(
        client, "https://example.com/embed", "model", ["probe"]
    )
    assert result is None


async def test_probe_encode_via_missing_embedding_key_returns_none(monkeypatch) -> None:
    """OpenAI shape: data list present but no 'embedding' key inside → None."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b'{"data": [{}]}')

    factory = _make_async_client_factory(handler)
    svc = EmbeddingService()
    client = factory(timeout=5)
    result = await svc._probe_encode_via(
        client, "https://example.com/embed", "model", ["probe"]
    )
    assert result is None


# ---------------------------------------------------------------------------
# _encode_llama_cpp / _encode_minimax / unknown backend
# ---------------------------------------------------------------------------


async def test_encode_llama_cpp_returns_parsed_embeddings(monkeypatch) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        import json as _json

        body = _json.loads(request.content)
        assert body == {"model": "nomic-embed-text", "input": ["hello", "world"]}
        return httpx.Response(
            200,
            content=b'{"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}]}',
        )

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService()
    results = await svc._encode_llama_cpp(["hello", "world"])
    assert len(results) == 2
    assert all(isinstance(r, np.ndarray) and r.dtype == np.float32 for r in results)
    assert results[0].shape == (2,)
    assert results[1].shape == (2,)
    assert len(captured) == 1


async def test_encode_minimax_sends_auth_and_group(monkeypatch) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        assert request.url.params.get("GroupId") == "gid"
        assert request.headers.get("Authorization") == "Bearer mkey"
        return httpx.Response(
            200,
            content=b'{"vectors": [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]}',
        )

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(minimax_api_key="mkey", minimax_group_id="gid")
    )
    results = await svc._encode_minimax(["t1", "t2"])
    assert len(results) == 2
    assert results[0].shape == (3,)
    assert results[1].shape == (3,)


async def test_probe_voyage_without_api_key_returns_false() -> None:
    svc = EmbeddingService(settings=EmbeddingSettings(voyage_api_key=None))
    assert await svc._probe_voyage() is False


async def test_voyage_probe_and_encode_skip_models_endpoint(monkeypatch) -> None:
    """Voyage has no /models: probe and encode both go straight to /embeddings."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/v1/embeddings"
        assert request.headers.get("Authorization") == "Bearer pa-test"
        import json as _json

        body = _json.loads(request.content)
        assert body["model"] == "voyage-4"
        assert set(body) == {"model", "input"}
        if body["input"] == ["probe"]:
            return httpx.Response(200, content=b'{"data": [{"embedding": [0.1, 0.2]}]}')
        assert body["input"] == ["hello"]
        return httpx.Response(200, content=b'{"data": [{"embedding": [3.0, 4.0]}]}')

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(backend="voyage", voyage_api_key="pa-test")
    )

    await svc.initialize()

    assert svc.backend_name() == "voyage"
    assert svc.model_name() == "voyage-4"
    assert svc.dimension() == 2
    vector = await svc.encode("hello")
    assert np.allclose(vector, np.array([0.6, 0.8], dtype=np.float32))
    assert [request.method for request in requests] == ["POST", "POST"]


def test_model_name_is_none_until_a_backend_is_selected() -> None:
    assert EmbeddingService().model_name() is None


async def test_encode_unknown_backend_raises() -> None:
    """An unexpected backend name fails loudly instead of returning a mock vector."""
    svc = EmbeddingService()
    svc._backend = "something-else"
    with pytest.raises(RuntimeError, match="Unknown embedding backend"):
        await svc._encode_chunk(["hello"])


# ---------------------------------------------------------------------------
# initialize() end-to-end probe chain (covers the orchestration logic at
# the top of embeddings.py that ties the probes together)
# ---------------------------------------------------------------------------


async def test_initialize_raises_when_all_probes_fail(
    monkeypatch,
) -> None:
    """All probes fail → LifecycleError, service stays uninitialized."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nothing reachable")

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(
            llama_cpp_enabled=True,
            minimax_enabled=False,  # skip so we don't need api_key/group_id
        )
    )
    with pytest.raises(RuntimeError, match="No semantic embedding backend"):
        await svc.initialize()
    assert svc.backend_name() == "uninitialized"
    assert svc.is_available() is False


async def test_initialize_selects_llama_cpp_when_first_probe_succeeds(
    monkeypatch,
) -> None:
    """When llama_cpp responds, it's the selected backend."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        if request.url.path.endswith("/v1/embeddings"):
            return httpx.Response(200, content=b'{"data": [{"embedding": [0.1, 0.2]}]}')
        return httpx.Response(404)

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(settings=EmbeddingSettings(minimax_enabled=False))
    await svc.initialize()
    assert svc.backend_name() == "llama_cpp"
    assert svc.is_available() is True
    assert svc.dimension() == 2


async def test_initialize_exception_in_probe_isolated_then_raises(
    monkeypatch,
) -> None:
    """An exception in one probe is logged; the chain continues and then fails hard."""
    # The probe methods already swallow httpx.HTTPError. We verify the
    # broader catch-all by injecting a probe that raises a non-HTTPError.
    call_count = {"i": 0}

    async def _flaky_probe(self) -> bool:
        call_count["i"] += 1
        raise RuntimeError("probe blew up")

    monkeypatch.setattr(
        "oneiric.observability.embeddings.EmbeddingService._probe_llama_cpp",
        _flaky_probe,
    )

    svc = EmbeddingService(settings=EmbeddingSettings(minimax_enabled=False))
    with pytest.raises(RuntimeError, match="No semantic embedding backend"):
        await svc.initialize()
    assert svc.backend_name() == "uninitialized"
    assert call_count["i"] == 1


async def test_encode_before_initialize_raises_runtime_error() -> None:
    """encode() guards against uninitialized state."""
    svc = EmbeddingService()
    with pytest.raises(RuntimeError, match="initialize"):
        await svc.encode("text")


async def test_encode_batch_before_initialize_raises_runtime_error() -> None:
    """encode_batch() guards against uninitialized state."""
    svc = EmbeddingService()
    with pytest.raises(RuntimeError, match="initialize"):
        await svc.encode_batch(["a", "b"])


async def test_encode_after_initialize_routes_to_selected_backend(monkeypatch) -> None:
    """encode() dispatches to the probe-selected backend's encode method."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        if request.url.path.endswith("/v1/embeddings"):
            # Return 2-dim embedding
            return httpx.Response(200, content=b'{"data": [{"embedding": [0.7, 0.8]}]}')
        return httpx.Response(404)

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(settings=EmbeddingSettings(minimax_enabled=False))
    await svc.initialize()
    assert svc.backend_name() == "llama_cpp"

    result = await svc.encode("hello")
    assert isinstance(result, np.ndarray)
    assert result.shape == (2,)


async def test_embed_trace_propagates_encode_failure(monkeypatch) -> None:
    """When the selected backend's encode raises, embed_trace propagates.

    A failed encode must not be replaced with a deterministic mock vector,
    which would put a meaningless vector in the semantic index.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        # Probe (GET /v1/models) succeeds
        if request.url.path.endswith("/v1/models"):
            return httpx.Response(200, content=b'{"data": []}')
        # Probe-encode (POST /v1/embeddings) succeeds with a real embedding
        if request.url.path.endswith("/v1/embeddings"):
            return httpx.Response(200, content=b'{"data": [{"embedding": [0.1, 0.2]}]}')
        return httpx.Response(404)

    # But the subsequent encode() call will raise
    async def _broken_encode(self, texts: list[str]) -> list[np.ndarray]:
        raise httpx.HTTPError("backend died mid-encode")

    _install_mock_client(monkeypatch, handler)
    monkeypatch.setattr(
        "oneiric.observability.embeddings.EmbeddingService._encode_llama_cpp",
        _broken_encode,
    )

    svc = EmbeddingService(settings=EmbeddingSettings(minimax_enabled=False))
    await svc.initialize()
    assert svc.backend_name() == "llama_cpp"

    with pytest.raises(httpx.HTTPError, match="backend died mid-encode"):
        await svc.embed_trace({"trace_id": "abc", "service": "s"})


# ---------------------------------------------------------------------------
# Fleet embedding contract, width cross-check, and direct-OpenAI leg
# ---------------------------------------------------------------------------


def test_fleet_embedding_constants_are_exported_from_service_module() -> None:
    assert FLEET_EMBEDDING_MODEL == "text-embedding-3-large"
    assert FLEET_EMBEDDING_DIM == 1024
    assert FLEET_EMBEDDING_SPACE == "openai:text-embedding-3-large:1024"


def test_embedding_settings_defaults_and_width_cross_check() -> None:
    settings = EmbeddingSettings()
    assert settings.llama_cpp_base_url == "http://localhost:8081"
    assert settings.dimension == FLEET_EMBEDDING_DIM
    assert settings.openai_base_url == "https://api.openai.com/v1"
    assert settings.openai_model == FLEET_EMBEDDING_MODEL
    assert "mock_fallback" not in EmbeddingSettings.model_fields
    assert "mock_dimension" not in EmbeddingSettings.model_fields
    assert "model2vec_enabled" not in EmbeddingSettings.model_fields
    assert "model2vec_model_name" not in EmbeddingSettings.model_fields
    assert "model2vec_cache_dir" not in EmbeddingSettings.model_fields

    for removed in ("model2vec", "mock"):
        with pytest.raises(ValueError):
            EmbeddingSettings(backend=removed)

    with pytest.raises(ValueError, match="fleet embedding width"):
        EmbeddingSettings(dimension=1536)


def test_embedding_service_rejects_non_fleet_width() -> None:
    settings = EmbeddingSettings()
    settings.dimension = 768
    with pytest.raises(ValueError, match="fleet embedding width"):
        EmbeddingService(settings=settings)


def test_otel_storage_width_accepts_above_1024_and_model_uses_fleet_dim() -> None:
    from oneiric.observability.models import TraceModel
    from oneiric.observability.settings import OTelStorageSettings

    assert OTelStorageSettings().embedding_dimension == FLEET_EMBEDDING_DIM
    assert OTelStorageSettings(embedding_dimension=1536).embedding_dimension == 1536
    assert OTelStorageSettings(embedding_dimension=3072).embedding_dimension == 3072
    with pytest.raises(ValueError):
        OTelStorageSettings(embedding_dimension=4097)

    embedding_column = TraceModel.__table__.columns["embedding"]
    assert embedding_column.type.dim == FLEET_EMBEDDING_DIM


async def test_probe_openai_without_api_key_returns_false() -> None:
    svc = EmbeddingService(settings=EmbeddingSettings(openai_api_key=None))
    assert await svc._probe_openai() is False
    assert svc._openai_adapter is None


async def test_probe_openai_uses_fleet_model_and_width(monkeypatch) -> None:
    from oneiric.adapters.embedding.openai import OpenAIEmbeddingAdapter

    captured: dict[str, object] = {}

    async def fake_init(self) -> None:
        captured["model"] = self._settings.model
        captured["dimensions"] = self._settings.dimensions
        captured["base_url"] = self._settings.base_url
        self._last_dimensions = FLEET_EMBEDDING_DIM

    monkeypatch.setattr(OpenAIEmbeddingAdapter, "init", fake_init)

    svc = EmbeddingService(settings=EmbeddingSettings(openai_api_key="sk-test"))
    assert await svc._probe_openai() is True
    assert captured == {
        "model": FLEET_EMBEDDING_MODEL,
        "dimensions": FLEET_EMBEDDING_DIM,
        "base_url": "https://api.openai.com/v1",
    }
    assert svc._backend_dim == FLEET_EMBEDDING_DIM


async def test_probe_openai_init_failure_returns_false(monkeypatch) -> None:
    from oneiric.adapters.embedding.openai import OpenAIEmbeddingAdapter
    from oneiric.core.lifecycle import LifecycleError

    async def failing_init(self) -> None:
        raise LifecycleError("unreachable")

    monkeypatch.setattr(OpenAIEmbeddingAdapter, "init", failing_init)

    svc = EmbeddingService(settings=EmbeddingSettings(openai_api_key="sk-test"))
    assert await svc._probe_openai() is False
    assert svc._openai_adapter is None


async def test_initialize_prefers_openai_direct_over_llama_cpp(monkeypatch) -> None:
    from oneiric.adapters.embedding.openai import OpenAIEmbeddingAdapter

    calls: list[str] = []

    async def fake_init(self) -> None:
        calls.append("openai_direct")
        self._last_dimensions = FLEET_EMBEDDING_DIM

    async def llama_probe(self) -> bool:
        calls.append("llama_cpp")
        return True

    monkeypatch.setattr(OpenAIEmbeddingAdapter, "init", fake_init)
    monkeypatch.setattr(EmbeddingService, "_probe_llama_cpp", llama_probe)

    svc = EmbeddingService(
        settings=EmbeddingSettings(
            openai_api_key="sk-test",
            minimax_enabled=False,
        )
    )
    await svc.initialize()
    assert svc.backend_name() == "openai_direct"
    assert svc.is_available() is True
    assert svc.dimension() == FLEET_EMBEDDING_DIM
    assert calls == ["openai_direct"]


async def test_encode_routes_to_openai_adapter() -> None:
    from oneiric.adapters.embedding.embedding_interface import (
        EmbeddingBatch,
        EmbeddingResult,
    )

    class FakeOpenAIAdapter:
        async def embed_texts(self, texts: list[str]) -> EmbeddingBatch:
            results = [
                EmbeddingResult(
                    text=text,
                    embedding=[1.0, 0.0],
                    model=FLEET_EMBEDDING_MODEL,
                    dimensions=2,
                )
                for text in texts
            ]
            return EmbeddingBatch(
                results=results,
                model=FLEET_EMBEDDING_MODEL,
                batch_size=len(results),
            )

    svc = EmbeddingService()
    svc._backend = "openai_direct"
    svc._openai_adapter = FakeOpenAIAdapter()

    single = await svc.encode("hello")
    assert single.shape == (2,)
    batch = await svc.encode_batch(["a", "b"])
    assert len(batch) == 2


async def test_initialize_raises_hard_when_no_leg_reachable(monkeypatch) -> None:
    """Default settings fail hard: the mock is never a fallback."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nothing reachable")

    _install_mock_client(monkeypatch, handler)
    svc = EmbeddingService(
        settings=EmbeddingSettings(
            openai_enabled=False,
            llama_cpp_enabled=True,
            minimax_enabled=False,
        )
    )
    with pytest.raises(RuntimeError, match="No semantic embedding backend"):
        await svc.initialize()
    assert svc.backend_name() == "uninitialized"
    assert svc.is_available() is False


async def test_probe_encode_via_sends_headers(monkeypatch) -> None:
    captured: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("Authorization")
        return httpx.Response(200, content=b'{"data": [{"embedding": [0.5, 0.6]}]}')

    factory = _make_async_client_factory(handler)
    svc = EmbeddingService()
    client = factory(timeout=5)
    result = await svc._probe_encode_via(
        client,
        "https://example.com/embed",
        "model",
        ["probe"],
        headers={"Authorization": "Bearer test-key"},
    )
    assert result is not None
    assert captured["authorization"] == "Bearer test-key"
