"""Map gateway HTTP prefixes onto Oneiric's routing ``Surface`` enum."""

from __future__ import annotations

from oneiric.routing import Surface

__all__ = [
    "SURFACE_BASE_PATHS",
    "surface_for_path",
    "upstream_suffix_for_path",
]

#: Ingress prefixes matching the retired gateway's layout.
SURFACE_BASE_PATHS: dict[Surface, str] = {
    Surface.ANTHROPIC: "/anthropic",
    Surface.OPENAI: "/v1",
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
    prefix = SURFACE_BASE_PATHS[surface]
    if not (path == prefix or path.startswith(f"{prefix}/")):
        raise ValueError(f"path {path!r} is not on the {surface.value} surface")
    suffix = path[len(prefix) :]
    if not suffix or suffix == "/":
        raise ValueError(f"path {path!r} does not name an upstream endpoint")
    return suffix if suffix.startswith("/") else f"/{suffix}"
