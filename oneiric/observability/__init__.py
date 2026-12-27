"""Lazy-loaded observability adapters.

Submodules here have heavy optional dependencies (pgvector for
``otel``, httpx-only for ``embeddings``). Importing this package must
NOT trigger those imports so consumers like akosha can pull in only
the embedding service without paying for pgvector.

Use module-level access:

    from oneiric.observability.embeddings import EmbeddingService
    from oneiric.observability.otel import OTelStorageAdapter

Or use the names exported below via lazy attribute access:

    from oneiric.observability import EmbeddingService  # works
    from oneiric.observability import OTelStorageAdapter  # works
"""

from __future__ import annotations

from typing import TYPE_CHECKING

__all__ = [
    "EmbeddingService",
    "EmbeddingSettings",
    "OTelStorageAdapter",
    "OTelStorageSettings",
]


if TYPE_CHECKING:
    from oneiric.observability.embedding_settings import EmbeddingSettings
    from oneiric.observability.embeddings import EmbeddingService
    from oneiric.observability.otel import OTelStorageAdapter
    from oneiric.observability.settings import OTelStorageSettings


_LAZY_EXPORTS = {
    "OTelStorageAdapter": ("oneiric.observability.otel", "OTelStorageAdapter"),
    "OTelStorageSettings": (
        "oneiric.observability.settings",
        "OTelStorageSettings",
    ),
    "EmbeddingService": (
        "oneiric.observability.embeddings",
        "EmbeddingService",
    ),
    "EmbeddingSettings": (
        "oneiric.observability.embedding_settings",
        "EmbeddingSettings",
    ),
}


def __getattr__(name: str):
    """Lazily resolve submodule exports on first attribute access.

    This keeps ``from oneiric.observability.embeddings import
    EmbeddingService`` working as expected, AND also enables
    ``from oneiric.observability import EmbeddingService``
    without forcing pgvector to load at package import time.
    """
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_path, attr_name = target
    import importlib

    module = importlib.import_module(module_path)
    value = getattr(module, attr_name)
    globals()[name] = value  # cache for subsequent access
    return value
