"""Static bearer-token authentication for the native LLM gateway.

The token lives in the fleet credential store, ``~/.config/secrets.env``,
under ``ONEIRIC_GATEWAY_TOKEN``. A launchd-spawned process inherits no
interactive environment, so the store is read directly when the variable is
not already exported.
"""

from __future__ import annotations

import hmac
import os
import re
from pathlib import Path

from starlette.requests import Request

__all__ = [
    "GATEWAY_TOKEN_ENV",
    "SECRETS_ENV",
    "resolve_gateway_token",
    "verify_token",
]

GATEWAY_TOKEN_ENV = "ONEIRIC_GATEWAY_TOKEN"

#: Operator credential store -- read directly for launchd-spawned processes.
SECRETS_ENV: Path = Path.home() / ".config" / "secrets.env"

_ASSIGNMENT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def _read_secret_file(name: str, path: Path | None = None) -> str | None:
    """Read one assignment from the operator credential store."""
    target = path or SECRETS_ENV
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _ASSIGNMENT.match(line)
        if match is None or match.group(1) != name:
            continue
        value = match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        return value or None
    return None


def resolve_gateway_token(path: Path | None = None) -> str | None:
    """Return the gateway static token, or ``None`` when unconfigured."""
    value = os.environ.get(GATEWAY_TOKEN_ENV, "").strip()
    if value:
        return value
    value = _read_secret_file(GATEWAY_TOKEN_ENV, path)
    return value or None


def verify_token(request: Request) -> bool:
    """Return True when the request carries the configured bearer token."""
    configured = resolve_gateway_token()
    if not configured:
        return False
    header = request.headers.get("authorization")
    if not header:
        return False
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return False
    return hmac.compare_digest(token.strip(), configured)
