"""Public-behavior tests for EmbeddingService trace helpers.

The hybrid chain itself is exercised in
``tests/adapters/observability/test_embedding_settings.py`` and
``tests/adapters/test_observability_embeddings.py``. This file focuses on
the trace-text construction helpers (``_build_text_from_trace``,
``_generate_cache_key``).

The old sentence-transformers integration tests are gone — the model
loader was replaced by the probe chain. The deterministic mock fallback is
gone too: the chain holds semantic legs only.
"""

from __future__ import annotations

import os

import pytest

from oneiric.adapters.observability.embeddings import EmbeddingService


@pytest.fixture
def embedding_service() -> EmbeddingService:
    """Create EmbeddingService instance."""
    return EmbeddingService()


@pytest.fixture(autouse=True)
def _clean_embedding_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """EmbeddingSettings reads ONEIRIC__EMBEDDINGS__* from the environment."""
    for key in list(os.environ):
        if key.startswith("ONEIRIC__EMBEDDINGS__"):
            monkeypatch.delenv(key, raising=False)


# ---------------------------------------------------------------------------
# _build_text_from_trace
# ---------------------------------------------------------------------------


def test_text_construction_success(embedding_service: EmbeddingService) -> None:
    """Test building text from trace dict."""
    trace = {
        "service": "mahavishnu",
        "operation": "process_repository",
        "status": "ERROR",
        "duration_ms": 2500,
        "attributes": {"http.status_code": 500, "error.message": "timeout"},
    }

    text = embedding_service._build_text_from_trace(trace)

    assert "mahavishnu" in text
    assert "process_repository" in text
    assert "ERROR" in text
    assert "2500ms" in text
    assert "http.status_code=500" in text


def test_text_construction_empty_attributes(
    embedding_service: EmbeddingService,
) -> None:
    """Test building text with no attributes."""
    trace = {
        "service": "test",
        "operation": "op",
        "status": "OK",
        "duration_ms": 100,
        "attributes": {},
    }

    text = embedding_service._build_text_from_trace(trace)

    assert "test op OK in 100ms" in text
    assert "attributes:" in text


# ---------------------------------------------------------------------------
# _generate_cache_key
# ---------------------------------------------------------------------------


def test_cache_key_generation(embedding_service: EmbeddingService) -> None:
    """Test cache key is deterministic."""
    trace1 = {"trace_id": "abc", "service": "test"}
    trace2 = {"trace_id": "abc", "service": "test"}
    trace3 = {"trace_id": "abc", "service": "different"}

    key1 = embedding_service._generate_cache_key(trace1)
    key2 = embedding_service._generate_cache_key(trace2)
    key3 = embedding_service._generate_cache_key(trace3)

    assert key1 == key2  # Same trace = same key
    assert key1 != key3  # Different trace = different key


def test_no_mock_fallback_embedding_helper(
    embedding_service: EmbeddingService,
) -> None:
    """The deterministic mock vector helper left the semantic chain."""
    assert not hasattr(embedding_service, "_generate_fallback_embedding")
