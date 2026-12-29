"""Provider-agnostic OpenAI-compatible embedding leg.

One :class:`OpenAICompatibleLegConfig` describes any OpenAI-compatible
embedding endpoint with four configuration values — ``base_url``, ``model``,
``dimensions`` and ``api_key`` (auth) — plus the declared width capability
and the base-URL convention. Direct OpenAI, Cohere's OpenAI-compatible
endpoint, a local llama.cpp server, or any future vendor is this one leg
type filled in differently; the transport (OpenAI SDK adapter or raw HTTP)
never branches on the provider name.

Base-URL conventions (deliberate — do not collapse them):

- ``"sdk"`` — ``base_url`` includes the API version (``/v1``), matching the
  OpenAI SDK and ``https://api.openai.com/v1``. The leg appends ``/embeddings``
  and ``/models`` to it.
- ``"bare_root"`` — ``base_url`` is a bare host root such as
  ``http://localhost:8081``. The leg appends ``/v1`` before the endpoint
  (``/v1/embeddings``, ``/v1/models``), preserving the llama.cpp convention.

The width request is driven by the declared capability (``native_width``,
``supports_server_truncation``, ``width_parameter``), never by the model's
name: ``dimensions`` is sent exactly when the target width differs from the
declared native width, under the vendor's own field name.
"""

from __future__ import annotations

from typing import Any, Literal, Self

import httpx2 as httpx
import numpy as np
from pydantic import BaseModel, Field, SecretStr, model_validator

type BaseUrlConvention = Literal["sdk", "bare_root"]
type OpenAICompatibleBackend = Literal["openai_direct", "voyage", "llama_cpp"]

#: Default OpenAI-compatible SDK base URL (includes the API version).
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

#: Voyage AI's OpenAI-compatible embeddings root (includes the API version).
DEFAULT_VOYAGE_BASE_URL = "https://api.voyageai.com/v1"


def _requires_width_request(
    dimensions: int | None,
    native_width: int | None,
) -> bool:
    return dimensions is not None and (
        native_width is None or dimensions != native_width
    )


def validate_width_capability(
    *,
    dimensions: int | None,
    native_width: int | None,
    supports_server_truncation: bool,
    width_parameter: str | None,
) -> None:
    """Validate a declared width capability against its target width.

    Raises:
        ValueError: If the target width is non-positive, exceeds the declared
            native width, or requires server-side truncation the leg cannot
            request.
    """
    if dimensions is None:
        return
    if dimensions <= 0:
        raise ValueError("dimensions must be a positive width")
    if native_width is not None and dimensions > native_width:
        raise ValueError(
            f"dimensions {dimensions} exceeds declared native_width {native_width}"
        )
    if _requires_width_request(dimensions, native_width) and (
        not supports_server_truncation or not width_parameter
    ):
        raise ValueError(
            f"target width {dimensions} needs server-side truncation via "
            "width_parameter, but this leg declares "
            f"supports_server_truncation={supports_server_truncation} "
            f"and width_parameter={width_parameter!r}"
        )


class OpenAICompatibleLegConfig(BaseModel):
    """Configuration for one OpenAI-compatible embedding endpoint.

    Attributes:
        base_url: Endpoint root. Its meaning is fixed by
            ``base_url_convention``.
        model: Model identifier sent in the request body.
        dimensions: Target output width; ``None`` requests the model default.
        api_key: Bearer credential; ``None`` sends no Authorization header.
        native_width: Declared native output width of the configured model.
            ``None`` means unknown, so a target width is requested through
            ``width_parameter``.
        supports_server_truncation: Whether the endpoint accepts the width
            parameter to truncate below its native width.
        width_parameter: Request field that selects the output width
            (per-vendor: ``dimensions``, ``output_dimension``,
            ``output_dimensionality``). ``None`` means the endpoint cannot set
            the width.
        base_url_convention: ``"sdk"`` when ``base_url`` already includes
            ``/v1``; ``"bare_root"`` when the leg must append ``/v1``.
        encoding_format: Optional ``encoding_format`` request field; ``None``
            omits it (llama.cpp rejects unknown body fields).
        has_models_endpoint: Whether the endpoint serves ``GET /models`` for
            the cheap reachability probe. Voyage serves ``/embeddings`` only,
            so its leg skips the models GET and probes with an embedding.
    """

    base_url: str = Field(min_length=1)
    model: str = Field(min_length=1)
    dimensions: int | None = None
    api_key: SecretStr | None = None
    native_width: int | None = None
    supports_server_truncation: bool = True
    width_parameter: str | None = "dimensions"
    base_url_convention: BaseUrlConvention = "sdk"
    encoding_format: str | None = None
    has_models_endpoint: bool = True

    @model_validator(mode="after")
    def _validate_width_capability(self) -> Self:
        validate_width_capability(
            dimensions=self.dimensions,
            native_width=self.native_width,
            supports_server_truncation=self.supports_server_truncation,
            width_parameter=self.width_parameter,
        )
        return self

    def _api_root(self) -> str:
        base = self.base_url.rstrip("/")
        if self.base_url_convention == "bare_root":
            return f"{base}/v1"
        return base

    def embeddings_url(self) -> str:
        """Full URL for the OpenAI-compatible embeddings endpoint."""
        return f"{self._api_root()}/embeddings"

    def models_url(self) -> str:
        """Full URL for the OpenAI-compatible models probe endpoint."""
        return f"{self._api_root()}/models"

    def headers(self) -> dict[str, str]:
        """Auth headers for this leg; empty when no credential is set."""
        if self.api_key is None:
            return {}
        secret = self.api_key.get_secret_value()
        if not secret:
            return {}
        return {"Authorization": f"Bearer {secret}"}

    def width_request_field(self) -> str | None:
        """Return the request field that sets the target width, if needed.

        The request is driven only by the declared capability on this leg —
        ``native_width``, ``supports_server_truncation`` and
        ``width_parameter`` — never by the model's name.
        """
        target = self.dimensions
        if target is None:
            return None
        native = self.native_width
        if native is not None and target == native:
            return None
        if not self.supports_server_truncation or not self.width_parameter:
            raise ValueError(
                f"target width {target} (native_width={native}) cannot be "
                "requested from this leg"
            )
        return self.width_parameter

    def request_body(
        self,
        texts: list[str],
        *,
        model: str | None = None,
        encoding_format: str | None = None,
    ) -> dict[str, Any]:
        """Build the JSON body for an embeddings request.

        Args:
            texts: Input texts.
            model: Optional model override; defaults to :attr:`model`.
            encoding_format: Optional encoding format override; defaults to
                :attr:`encoding_format`.
        """
        body: dict[str, Any] = {
            "model": model or self.model,
            "input": texts,
        }
        width_field = self.width_request_field()
        if width_field is not None:
            body[width_field] = self.dimensions
        fmt = encoding_format if encoding_format is not None else self.encoding_format
        if fmt is not None:
            body["encoding_format"] = fmt
        return body


async def post_embedding_probe(
    client: httpx.AsyncClient,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> np.ndarray | None:
    """POST a probe embedding and return the first vector, or ``None``."""
    try:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code != 200:
            return None
        body = resp.json()
        data = body.get("data") or []
        if data and "embedding" in data[0]:
            return np.asarray(data[0]["embedding"], dtype=np.float32)
    except httpx.HTTPError, ValueError, KeyError:
        return None
    return None


class OpenAICompatibleHTTPLeg:
    """Raw HTTP transport for an OpenAI-compatible embeddings endpoint.

    Every URL, header and request body comes from one
    :class:`OpenAICompatibleLegConfig`. The ``llama_cpp`` chain leg uses this
    transport with the bare-root convention so a local server needs no SDK
    dependency; the ``openai_direct`` leg feeds the same config into the
    OpenAI SDK adapter.
    """

    def __init__(
        self,
        config: OpenAICompatibleLegConfig,
        timeout: float = 30.0,
    ) -> None:
        self._config = config
        self._timeout = timeout

    @property
    def config(self) -> OpenAICompatibleLegConfig:
        return self._config

    def _headers(self) -> dict[str, str] | None:
        headers = self._config.headers()
        return headers or None

    async def probe(self) -> np.ndarray | None:
        """Probe the endpoint; return one probe vector, or ``None``.

        Endpoints that serve ``/models`` get the cheap GET first (existing
        behaviour). Endpoints that do not get the probe embedding directly --
        the embedding request is the only reachability signal they offer.
        """
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                if self._config.has_models_endpoint:
                    resp = await client.get(
                        self._config.models_url(),
                        headers=self._headers(),
                    )
                    if resp.status_code != 200:
                        return None
                return await post_embedding_probe(
                    client,
                    self._config.embeddings_url(),
                    self._config.request_body(["probe"]),
                    headers=self._headers(),
                )
        except httpx.HTTPError:
            return None

    async def encode(self, texts: list[str]) -> list[np.ndarray]:
        """Embed ``texts`` and return float32 vectors in response order."""
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.post(
                self._config.embeddings_url(),
                json=self._config.request_body(texts),
                headers=self._headers(),
            )
            resp.raise_for_status()
            body = resp.json()
            return [
                np.asarray(item["embedding"], dtype=np.float32) for item in body["data"]
            ]
