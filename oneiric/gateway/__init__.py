"""Native LLM routing gateway: a transparent protocol-preserving proxy."""

from __future__ import annotations

from .auth import GATEWAY_TOKEN_ENV, resolve_gateway_token, verify_token
from .server import build_app
from .surfaces import SURFACE_BASE_PATHS, surface_for_path, upstream_suffix_for_path

__all__ = [
    "GATEWAY_TOKEN_ENV",
    "SURFACE_BASE_PATHS",
    "build_app",
    "resolve_gateway_token",
    "surface_for_path",
    "upstream_suffix_for_path",
    "verify_token",
]
