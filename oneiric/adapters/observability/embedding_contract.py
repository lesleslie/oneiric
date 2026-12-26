"""Fleet embedding-space contract.

Single declaration of the index embedding space every Bodai component shares:
the model, the width and the space id. The observability embedding service and
storage/substrate settings resolve their defaults from here, and
``oneiric.adapters.observability.embeddings`` re-exports the names so consumers
such as Akosha can adopt them from the module that owns the chain.
"""

from __future__ import annotations

from typing import Literal

#: Leg names shared by ``SubstrateSettings.embedding__backend`` and
#: ``EmbeddingSettings.backend``. They are the legs ``EmbeddingService`` can
#: actually select; there is no ``fastembed`` leg and the local llama.cpp leg
#: is named ``llama_cpp``.
type EmbeddingBackend = Literal[
    "openai_direct",
    "llama_cpp",
    "minimax",
    "model2vec",
    "mock",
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
