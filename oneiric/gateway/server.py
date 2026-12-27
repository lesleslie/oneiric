"""Native LLM routing gateway server.

A thin transparent proxy over the shipped provider catalogue. It verifies the
static gateway token, resolves the requested model on the ingress surface,
replaces the caller's credential with the selected provider's key, and streams
the upstream response bytes back with no idle read timeout.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx2 as httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from oneiric.routing import (
    Catalogue,
    Surface,
    load_catalogue,
    resolve_model_id,
    resolve_provider,
    resolve_task_model,
)

from .auth import verify_token
from .surfaces import (
    SURFACE_ENDPOINTS,
    surface_for_path,
    upstream_suffix_for_path,
)

logger = logging.getLogger(__name__)

__all__ = ["build_app"]

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",  # codespell:ignore te — HTTP hop-by-hop header (RFC 9110)
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        "authorization",
        "x-api-key",
    }
)

_REQUEST_TIMEOUT = httpx.Timeout(connect=30.0, read=None, write=None, pool=None)
_FALLBACK_TASK = "FALLBACK"


def _upstream_entries(catalogue: Catalogue) -> list[dict[str, Any]]:
    """Return configured providers as health entries, in fallback order."""
    by_name = {provider.name: provider for provider in catalogue.providers}
    names = list(dict.fromkeys((*catalogue.fallback_chain, *by_name)))
    entries: list[dict[str, Any]] = []
    for name in names:
        provider = by_name.get(name)
        if provider is None or not provider.enabled:
            continue
        entries.append(
            {
                "surface": provider.wire_format.value,
                "provider": provider.name,
                "base_url": provider.base_url,
                "models": sorted(set(provider.models.values())),
            }
        )
    return entries


async def _health(request: Request) -> JSONResponse:
    """Report the gateway status and the upstreams it can serve."""
    catalogue: Catalogue = request.app.state.catalogue
    return JSONResponse({"status": "ok", "upstreams": _upstream_entries(catalogue)})


def _json_object(body: bytes) -> dict[str, Any] | None:
    """Parse a JSON object body, returning None when it is not one."""
    try:
        payload = json.loads(body)
    except UnicodeDecodeError, ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _requested_model(payload: dict[str, Any] | None) -> str | None:
    """Return the request's model id when it is a non-empty string."""
    if payload is None:
        return None
    value = payload.get("model")
    return value if isinstance(value, str) and value else None


def _rewrite_model(body: bytes, model: str) -> bytes:
    """Rewrite the JSON body's model field to the resolved upstream id."""
    payload = _json_object(body)
    if payload is None or payload.get("model") == model:
        return body
    payload["model"] = model
    return json.dumps(payload).encode("utf-8")


def _first_surface_provider(catalogue: Catalogue, surface: Surface) -> Any:
    """Return the first connectable provider for a surface, in fallback order."""
    by_name = {provider.name: provider for provider in catalogue.providers}
    names = list(dict.fromkeys((*catalogue.fallback_chain, *by_name)))
    for name in names:
        provider = by_name.get(name)
        if provider is None or not provider.enabled or provider.wire_format != surface:
            continue
        candidate_model = next(iter(provider.models.values()), None)
        if candidate_model is None:
            continue
        try:
            return resolve_provider(candidate_model, surface, catalogue)
        except LookupError:
            continue
    raise LookupError(f"no configured {surface.value} provider")


def _select_provider(
    catalogue: Catalogue, surface: Surface, requested_model: str | None
) -> tuple[Any, str]:
    """Resolve a request model and provider for the ingress surface."""
    if requested_model is None:
        fallback_model = resolve_task_model(_FALLBACK_TASK, catalogue)
        if fallback_model is None:
            raise LookupError(f"no {_FALLBACK_TASK} route configured")
        return resolve_provider(fallback_model, surface, catalogue), fallback_model

    resolved = resolve_model_id(requested_model, catalogue)
    try:
        return resolve_provider(resolved, surface, catalogue), resolved
    except LookupError:
        known = {
            model
            for provider in catalogue.providers
            for model in provider.models.values()
        }
        known.update(catalogue.alias_map)
        if resolved in known or requested_model in catalogue.alias_map:
            raise
        provider = _first_surface_provider(catalogue, surface)
        return provider, requested_model


def _upstream_headers(request: Request, provider: Any) -> dict[str, str]:
    """Build upstream headers, replacing the caller credential with the provider key."""
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in _HOP_BY_HOP_HEADERS or lower.startswith("x-bf-"):
            continue
        headers[name] = value

    api_key = provider.api_key.get_secret_value()
    if api_key:
        if provider.wire_format is Surface.ANTHROPIC:
            headers["x-api-key"] = api_key
        else:
            headers["Authorization"] = f"Bearer {api_key}"
    for name, value in provider.default_headers.items():
        headers[name] = value
    return headers


def _build_client(app: Starlette) -> httpx.AsyncClient:
    """Create an upstream client, allowing tests to inject a transport."""
    transport = getattr(app.state, "transport", None)
    kwargs: dict[str, Any] = {"timeout": _REQUEST_TIMEOUT}
    if transport is not None:
        kwargs["transport"] = transport
    return httpx.AsyncClient(**kwargs)


async def _proxy(request: Request) -> JSONResponse | StreamingResponse:
    """Verify, route and transparently proxy one gateway request."""
    if not verify_token(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    surface = surface_for_path(request.url.path)
    if surface is None:
        return JSONResponse({"error": "not found"}, status_code=404)

    catalogue: Catalogue = request.app.state.catalogue
    body = await request.body()
    payload = _json_object(body)
    requested_model = _requested_model(payload)

    try:
        provider, upstream_model = _select_provider(catalogue, surface, requested_model)
        suffix = upstream_suffix_for_path(surface, request.url.path)
    except (LookupError, ValueError) as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)

    if requested_model is not None and upstream_model != requested_model:
        body = _rewrite_model(body, upstream_model)

    upstream_url = f"{provider.base_url.rstrip('/')}/{suffix.lstrip('/')}"
    if request.url.query:
        upstream_url = f"{upstream_url}?{request.url.query}"

    headers = _upstream_headers(request, provider)
    client = _build_client(request.app)
    upstream_request = client.build_request(
        request.method,
        upstream_url,
        headers=headers,
        content=body,
    )
    try:
        upstream_response = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        logger.warning(
            "routing.gateway.upstream_error",
            extra={"error": str(exc), "surface": surface.value},
        )
        return JSONResponse({"error": "upstream request failed"}, status_code=502)

    response_headers = {
        name: value
        for name, value in upstream_response.headers.items()
        if name.lower() not in _HOP_BY_HOP_HEADERS and name.lower() != "content-length"
    }
    logger.info(
        "routing.gateway.request",
        extra={
            "surface": surface.value,
            "provider": provider.name,
            "model": upstream_model,
            "status": upstream_response.status_code,
        },
    )

    buffered = upstream_response.is_stream_consumed

    async def _stream() -> AsyncIterator[bytes]:
        try:
            if buffered:
                yield upstream_response.content
                return
            async for chunk in upstream_response.aiter_raw():
                yield chunk
        finally:
            await upstream_response.aclose()
            await client.aclose()

    return StreamingResponse(
        _stream(),
        status_code=upstream_response.status_code,
        headers=response_headers,
    )


def build_app(
    catalogue: Catalogue | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    """Build the gateway ASGI app.

    Args:
        catalogue: Routing catalogue; loaded from the shipped catalogue and
            operator layers when omitted.
        transport: Optional httpx2 transport, used by tests.
    """
    routes = [Route("/health", _health, methods=["GET"])]
    routes.extend(
        Route(path, _proxy, methods=["POST"]) for _surface, path in SURFACE_ENDPOINTS
    )
    app = Starlette(routes=routes)
    app.state.catalogue = catalogue if catalogue is not None else load_catalogue()
    app.state.transport = transport
    return app
