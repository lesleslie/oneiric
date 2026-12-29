"""Fleet embedding-space contract.

Single declaration of the index embedding space every Bodai component shares:
the model, the width and the space id. The observability embedding service and
storage/substrate settings resolve their defaults from here, and
``oneiric.observability.embeddings`` re-exports the names so consumers
such as Akosha can adopt them from the module that owns the chain.
"""

from __future__ import annotations

from typing import Literal

#: Leg names shared by ``SubstrateSettings.embedding__backend`` and
#: ``EmbeddingSettings.backend``. They are the semantic legs
#: ``EmbeddingService`` can select; there is no ``fastembed`` leg and the
#: local llama.cpp leg is named ``llama_cpp``. MiniMax is not an embedding
#: provider (it has no embedding model), so it has no leg. The offline
#: ``model2vec`` leg and the deterministic ``mock`` fallback are not part of
#: the chain: a different model is a different vector space, not a failover,
#: and a mock vector is not semantic.
type EmbeddingBackend = Literal[
    "openai_direct",
    "voyage",
    "llama_cpp",
]

#: Fleet index embedding model. ``text-embedding-3-large`` is natively 3072
#: wide and Matryoshka-truncatable, so the fleet can request the fleet width
#: on every OpenAI leg.
FLEET_EMBEDDING_MODEL: str = "text-embedding-3-large"

#: Fleet index width. Every stored vector and every provider request targets
#: this width; a configured width that disagrees is rejected at construction.
FLEET_EMBEDDING_DIM: int = 1024

#: Fleet space id, following the ``provider:model:dimensions`` convention the
#: other Bodai components use.
FLEET_EMBEDDING_SPACE: str = f"openai:{FLEET_EMBEDDING_MODEL}:{FLEET_EMBEDDING_DIM}"
