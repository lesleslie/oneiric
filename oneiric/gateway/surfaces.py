"""Map gateway HTTP prefixes onto Oneiric's routing ``Surface`` enum."""

from __future__ import annotations

from oneiric.routing import Surface

__all__ = [
    "SURFACE_BASE_PATHS",
    "SURFACE_ENDPOINTS",
    "surface_for_path",
    "upstream_suffix_for_path",
]

#: Ingress prefixes matching the retired gateway's layout.
SURFACE_BASE_PATHS: dict[Surface, str] = {
    Surface.ANTHROPIC: "/anthropic",
    Surface.OPENAI: "/v1",
}

#: Exact ingress endpoints and the suffix appended to a provider's base URL.
SURFACE_ENDPOINTS: dict[tuple[Surface, str], str] = {
    (Surface.ANTHROPIC, "/anthropic/v1/messages"): "/v1/messages",
    (
        Surface.ANTHROPIC,
        "/anthropic/v1/messages/count_tokens",
    ): "/v1/messages/count_tokens",
    (Surface.OPENAI, "/v1/chat/completions"): "/chat/completions",
}


def surface_for_path(path: str) -> Surface | None:
    """Return the protocol surface for a gateway request path."""
    normalized = path or "/"
    for surface, prefix in SURFACE_BASE_PATHS.items():
        if normalized == prefix or normalized.startswith(f"{prefix}/"):
            return surface
    return None


def upstream_suffix_for_path(surface: Surface, path: str) -> str:
    """Return the path suffix to append to a provider's configured base URL.

    The provider's ``base_url`` already carries its protocol prefix (for
    example ``https://api.minimax.io/anthropic``), so an ingress path
    ``/anthropic/v1/messages`` maps to the suffix ``/v1/messages``.
    """
    suffix = SURFACE_ENDPOINTS.get((surface, path))
    if suffix is None:
        raise ValueError(f"path {path!r} is not a supported {surface.value} endpoint")
    return suffix
