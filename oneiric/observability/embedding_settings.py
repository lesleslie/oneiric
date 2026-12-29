"""Settings for the hybrid EmbeddingService probe chain.

Defines the per-backend config that ``EmbeddingService`` reads at
``initialize()`` time. Each backend has an ``enabled`` flag plus the
URL/model/timeout fields needed for its probe and encode call. Setting
``backend`` restricts the chain to that single leg.

The chain holds semantic legs only (``openai_direct``, ``voyage``,
``llama_cpp``, ``minimax``). There is no offline model2vec leg and no mock
fallback: when no leg answers, ``EmbeddingService.initialize()`` raises
rather than landing on a vector space that means nothing.

The configured ``dimension`` is cross-checked against the fleet embedding
width at construction time: a settings object carrying any other width is
rejected before a request is ever sent.

``EmbeddingSettings`` is a ``pydantic_settings.BaseSettings``: field names
map to ``ONEIRIC__EMBEDDINGS__<FIELD>`` environment variables, e.g.
``ONEIRIC__EMBEDDINGS__LLAMA_CPP_BASE_URL``. ``from_env()`` additionally
accepts the nested ``__`` spelling (``...__LLAMA_CPP__BASE_URL``). The
substrate's ``embedding__*`` knobs resolve into this model through
``EmbeddingSettings.from_substrate(...)``.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from oneiric.adapters.embedding.openai_compatible import (
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_VOYAGE_BASE_URL,
    OpenAICompatibleBackend,
    OpenAICompatibleLegConfig,
)
from oneiric.observability.embedding_contract import (
    FLEET_EMBEDDING_DIM,
    FLEET_EMBEDDING_MODEL,
    EmbeddingBackend,
)

if TYPE_CHECKING:
    from oneiric.core.substrate_settings import SubstrateSettings

_ENV_PREFIX = "ONEIRIC__EMBEDDINGS__"


class EmbeddingSettings(BaseSettings):
    """Configuration for the hybrid EmbeddingService backend chain.

    All backends are opt-in via ``enabled: bool``. Backends with
    missing or unreachable dependencies auto-skip during probe (see
    ``EmbeddingService.initialize``). By default the chain order is fixed
    by the ``EmbeddingService`` implementation; ``backend`` selects a
    single leg instead of probing the chain. Environment variables use the
    ``ONEIRIC__EMBEDDINGS__`` prefix and explicit keyword arguments win over
    the environment.

    Attributes:
        dimension: Output width. Must equal ``FLEET_EMBEDDING_DIM``.
        normalize: L2-normalize vectors returned by ``EmbeddingService``.
        batch_size: Maximum texts per encode request.
        backend: Restrict the chain to one leg; ``None`` probes the chain.
        llama_cpp_enabled: Whether to probe llama.cpp server.
        llama_cpp_base_url: llama-server bare root (the leg appends ``/v1``).
        llama_cpp_model: Embedding model name to request from llama-server.
        llama_cpp_api_key: Optional Bearer credential for llama-server.
        llama_cpp_timeout_seconds: Probe + encode timeout.
        openai_enabled: Whether to probe the OpenAI-compatible leg.
        openai_api_key: OpenAI-compatible API key. Absent → the leg is skipped.
        openai_base_url: OpenAI-compatible SDK base URL (includes ``/v1``).
        openai_model: Model requested on the OpenAI-compatible leg.
        openai_timeout_seconds: OpenAI-compatible request timeout.
        openai_native_width: Declared native output width of the configured
            model. ``None`` means unknown, so the target width is requested
            through ``openai_width_parameter``.
        openai_supports_server_truncation: Whether the endpoint accepts its
            width parameter to truncate below its native width.
        openai_width_parameter: Request field that selects the output width
            (per-vendor: ``dimensions``, ``output_dimension``,
            ``output_dimensionality``); ``None`` means the endpoint cannot set
            the width.
        voyage_enabled: Whether to probe Voyage AI (api.voyageai.com).
        voyage_api_key: Voyage API key. Absent → the leg is skipped.
        voyage_base_url: Voyage API root (includes ``/v1``).
        voyage_model: Voyage embedding model (default ``voyage-4``, 1024-dim
            default).
        voyage_timeout_seconds: Probe + encode timeout.
        voyage_native_width: Declared native output width of the configured
            Voyage model. ``None`` means unknown, so the target width is
            requested through ``voyage_width_parameter``.
        voyage_supports_server_truncation: Whether Voyage accepts
            ``output_dimension`` to truncate below its native width.
        voyage_width_parameter: Request field that selects the Voyage output
            width (``output_dimension``).
        minimax_enabled: Whether to probe MiniMax (api.minimax.chat).
        minimax_api_key: Bearer token (usually ``${MINIMAX_API_KEY}``).
        minimax_group_id: Group ID query param (usually ``${MINIMAX_GROUP_ID}``).
        minimax_base_url: MiniMax HTTP root (default ``https://api.minimax.chat/v1``).
        minimax_model: MiniMax embedding model (default ``embo-01``).
        minimax_timeout_seconds: Probe + encode timeout.
    """

    model_config = SettingsConfigDict(
        env_prefix=_ENV_PREFIX,
        extra="ignore",
        env_file=None,
    )

    # Fleet width contract
    dimension: int = Field(
        default=FLEET_EMBEDDING_DIM,
        ge=64,
        le=4096,
        description="Configured output width; must equal FLEET_EMBEDDING_DIM.",
    )
    normalize: bool = Field(
        default=True,
        description="L2-normalize vectors returned by the embedding service.",
    )
    batch_size: int = Field(
        default=32,
        ge=1,
        le=1024,
        description="Maximum number of texts sent in one encode request.",
    )

    # Leg selection (None probes the chain in its fixed order)
    backend: EmbeddingBackend | None = Field(
        default=None,
        description=(
            "Restrict the chain to a single semantic leg. None probes the "
            "full chain in order."
        ),
    )

    # llama.cpp server (local, bare-root convention)
    llama_cpp_enabled: bool = True
    llama_cpp_base_url: str = "http://localhost:8081"
    llama_cpp_model: str = "nomic-embed-text"
    llama_cpp_api_key: str | None = None
    llama_cpp_timeout_seconds: float = Field(default=5, gt=0, le=300)

    # OpenAI-compatible endpoint (fleet index leg, SDK convention includes /v1)
    openai_enabled: bool = True
    openai_api_key: str | None = None
    openai_base_url: str = DEFAULT_OPENAI_BASE_URL
    openai_model: str = FLEET_EMBEDDING_MODEL
    openai_timeout_seconds: float = Field(default=30, gt=0, le=300)
    openai_native_width: int | None = None
    openai_supports_server_truncation: bool = True
    openai_width_parameter: str | None = "dimensions"

    # Voyage AI (cloud; OpenAI-compatible JSON, own width field, no /models)
    voyage_enabled: bool = True
    voyage_api_key: str | None = None
    voyage_base_url: str = DEFAULT_VOYAGE_BASE_URL
    voyage_model: str = "voyage-4"
    voyage_timeout_seconds: float = Field(default=30, gt=0, le=300)
    voyage_native_width: int | None = 1024
    voyage_supports_server_truncation: bool = True
    voyage_width_parameter: str | None = "output_dimension"

    # MiniMax / ZhipuAI (cloud)
    minimax_enabled: bool = True
    minimax_api_key: str | None = None
    minimax_group_id: str | None = None
    minimax_base_url: str = "https://api.minimax.chat/v1"
    minimax_model: str = "embo-01"
    minimax_timeout_seconds: float = Field(default=30, gt=0, le=300)

    @model_validator(mode="after")
    def _require_fleet_width(self) -> Self:
        if self.dimension != FLEET_EMBEDDING_DIM:
            raise ValueError(
                "EmbeddingSettings.dimension must equal the fleet embedding "
                f"width {FLEET_EMBEDDING_DIM}; got {self.dimension}"
            )
        return self

    def openai_compatible_config(
        self,
        backend: OpenAICompatibleBackend,
    ) -> OpenAICompatibleLegConfig:
        """Build the generic OpenAI-compatible leg config for ``backend``.

        Both OpenAI-compatible legs are one leg type over
        ``(base_url, model, dimensions, auth)``; only the deliberate base-URL
        convention differs:

        - ``openai_direct`` uses the SDK convention: ``base_url`` includes
          ``/v1`` (e.g. ``https://api.openai.com/v1``) and the endpoint is
          ``{base_url}/embeddings``.
        - ``llama_cpp`` uses the llama.cpp bare-root convention: ``base_url``
          is ``http://localhost:8081`` and the leg appends ``/v1``. llama.cpp
          rejects unknown body fields, so ``dimensions`` is never requested
          on this leg.
        """
        if backend == "openai_direct":
            return OpenAICompatibleLegConfig(
                base_url=self.openai_base_url,
                model=self.openai_model,
                dimensions=self.dimension,
                api_key=(
                    SecretStr(self.openai_api_key) if self.openai_api_key else None
                ),
                native_width=self.openai_native_width,
                supports_server_truncation=self.openai_supports_server_truncation,
                width_parameter=self.openai_width_parameter,
                base_url_convention="sdk",
            )
        if backend == "llama_cpp":
            return OpenAICompatibleLegConfig(
                base_url=self.llama_cpp_base_url,
                model=self.llama_cpp_model,
                dimensions=None,
                api_key=(
                    SecretStr(self.llama_cpp_api_key)
                    if self.llama_cpp_api_key
                    else None
                ),
                base_url_convention="bare_root",
            )
        raise ValueError(
            f"backend {backend!r} is not an OpenAI-compatible embedding leg"
        )

    def voyage_leg_config(self) -> OpenAICompatibleLegConfig:
        """Build the Voyage AI leg config.

        Voyage serves an OpenAI-shaped embeddings endpoint at
        ``https://api.voyageai.com/v1/embeddings`` and authenticates with a
        Bearer key, but has no ``/models`` route and selects output width with
        ``output_dimension``. The default 1024 target equals the native width
        of the Voyage 4 models, so the width field is omitted until a
        deployment asks for another width.
        """
        return OpenAICompatibleLegConfig(
            base_url=self.voyage_base_url,
            model=self.voyage_model,
            dimensions=self.dimension,
            api_key=(SecretStr(self.voyage_api_key) if self.voyage_api_key else None),
            native_width=self.voyage_native_width,
            supports_server_truncation=self.voyage_supports_server_truncation,
            width_parameter=self.voyage_width_parameter,
            base_url_convention="sdk",
            has_models_endpoint=False,
        )

    @classmethod
    def from_env(cls) -> Self:
        """Build chain settings from ``ONEIRIC__EMBEDDINGS__*`` env vars.

        ``BaseSettings`` already reads the flat form
        (``ONEIRIC__EMBEDDINGS__OPENAI_API_KEY``). This factory also accepts
        the nested ``__`` spelling used in layered config
        (``ONEIRIC__EMBEDDINGS__LLAMA_CPP__BASE_URL`` → ``llama_cpp_base_url``).
        """
        overrides: dict[str, Any] = {}
        for key, value in os.environ.items():
            if not key.upper().startswith(_ENV_PREFIX):
                continue
            tail = key[len(_ENV_PREFIX) :].lower().replace("__", "_")
            if tail in cls.model_fields:
                overrides[tail] = value
        return cls(**overrides)

    @classmethod
    def from_substrate(cls, substrate: SubstrateSettings) -> Self:
        """Resolve the substrate's ``embedding__*`` knobs into chain settings.

        Every substrate embedding knob has a consumer here:

        - ``embedding__backend`` → :attr:`backend`
        - ``embedding__model`` → the selected leg's model field
        - ``embedding__dim`` → :attr:`dimension`
        - ``embedding__normalize`` → :attr:`normalize`
        - ``embedding__batch_size`` → :attr:`batch_size`
        - ``embedding__timeout_seconds`` → the selected leg's timeout
        - ``embedding__endpoint_url`` → the selected leg's base URL

        Every leg in the chain is an HTTP OpenAI-compatible endpoint, so each
        accepts model, timeout and endpoint. A width other than the fleet
        width is rejected by the model validator.
        """
        backend = substrate.embedding__backend
        width = substrate.embedding__dim
        overrides: dict[str, Any] = {
            "backend": backend,
            "dimension": width,
            "normalize": substrate.embedding__normalize,
            "batch_size": substrate.embedding__batch_size,
        }
        model = substrate.embedding__model
        timeout = substrate.embedding__timeout_seconds
        endpoint = substrate.embedding__endpoint_url
        if backend == "openai_direct":
            overrides["openai_model"] = model
            overrides["openai_timeout_seconds"] = timeout
            if endpoint is not None:
                overrides["openai_base_url"] = endpoint
        elif backend == "llama_cpp":
            overrides["llama_cpp_model"] = model
            overrides["llama_cpp_timeout_seconds"] = timeout
            if endpoint is not None:
                overrides["llama_cpp_base_url"] = endpoint
        elif backend == "minimax":
            overrides["minimax_model"] = model
            overrides["minimax_timeout_seconds"] = timeout
            if endpoint is not None:
                overrides["minimax_base_url"] = endpoint
        elif backend == "voyage":
            overrides["voyage_model"] = model
            overrides["voyage_timeout_seconds"] = timeout
            if endpoint is not None:
                overrides["voyage_base_url"] = endpoint
        return cls(**overrides)
