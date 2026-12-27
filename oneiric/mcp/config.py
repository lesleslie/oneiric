"""Auth configuration for the oneiric FastMCP server.

Loads the ``auth:`` section from oneiric's YAML settings layers +
ONEIRIC_AUTH_* env vars and converts it into mcp-common's ``AuthConfig`` +
a map of ``IdentityProvider`` instances.

REQ-006: settings file with env-var override, per oneiric's existing
layered-config convention.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml
from mcp_common.auth.config import AuthConfig
from mcp_common.auth.identity import IdentityProviderSpec, validate_auth_config
from mcp_common.auth.provider import IdentityProvider
from pydantic import BaseModel, ConfigDict, Field


def load_yaml_auth_section(yaml_path: Path) -> dict[str, Any]:
    """Read oneiric settings YAML and return the ``auth:`` section dict.

    REQ-006: YAML is the source of truth when env vars don't override.
    Returns an empty dict when the file is missing (trusted-network
    default — operators haven't opted into auth).
    Raises a clear error when the file exists but is malformed or the
    ``auth:`` section has wrong shape.
    """
    if not yaml_path.exists():
        return {}
    try:
        data = yaml.safe_load(yaml_path.read_text())
    except yaml.YAMLError as exc:
        raise RuntimeError(
            f"Failed to parse {yaml_path}: {exc}. Fix the YAML or unset the env var."
        ) from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise TypeError(
            f"{yaml_path} must contain a YAML mapping at the top level "
            f"(got {type(data).__name__})."
        )
    auth = data.get("auth", {})
    if auth is None:
        return {}
    if not isinstance(auth, dict):
        raise TypeError(
            f"{yaml_path}'s 'auth:' section must be a mapping "
            f"(got {type(auth).__name__})."
        )
    return dict(auth)


class OneiricMCPAuthConfig(BaseModel):
    """Resolved auth settings for the oneiric FastMCP server.

    A Pydantic model (not a stdlib dataclass) so pydantic-settings binds
    the ``auth:`` block from the YAML layers — the committed project layer
    (``settings/oneiric.yaml``) and the XDG layers. Env vars never reach
    this model through the source chain: ``oneiric.core._sources`` keeps
    ``auth:`` out of the env and dotenv payloads, and :meth:`from_env`
    applies the ``ONEIRIC_AUTH_*`` overlay at the call site.

    Unknown keys are ignored (``extra="ignore"``) so a stale operator key
    (e.g. the pre-migration ``provider_configs``) cannot break boot.
    """

    model_config = ConfigDict(extra="ignore")

    enabled: bool = False
    service_name: str = "oneiric"
    default_provider: str | None = None
    trusted_issuers: list[str] = Field(default_factory=list)
    # Provider-specific config keyed by provider name. Each entry maps
    # to the config payload the matching factory consumes (constructed
    # lazily so secrets aren't loaded until the server starts).
    # Field name ``providers`` matches the operator-facing YAML key
    # (``auth.providers.<name>``) and the pre-migration legacy shape
    # (``~/.oneiric/settings.yaml:auth.providers``). REQ-CLI-XDG-002.
    providers: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @classmethod
    def from_env(cls, raw: dict[str, Any]) -> OneiricMCPAuthConfig:
        """Construct from YAML-merged dict + env vars.

        Precedence: env var > YAML value > default. The ``raw`` dict is
        the merged auth config (XDG + project layers, all applied); env
        vars are applied LAST so they win. The ``raw`` dict can come
        from two sources:
          1. The pre-migration legacy ``load_yaml_auth_section()`` (only
             used in tests now).
          2. ``settings.auth.model_dump()`` from the post-Phase-2 typed
             ``OneiricSettings.auth`` (canonical path).
        Both shapes use the same field names since the rename above.

        Only the single-underscore ``ONEIRIC_AUTH_*`` vars are read here;
        the nested ``ONEIRIC_AUTH__*`` form is excluded from the env
        source and never binds.
        """
        enabled_str = os.getenv("ONEIRIC_AUTH_ENABLED")
        if enabled_str is not None:
            enabled = enabled_str.lower() in ("true", "1", "yes")
        else:
            enabled = bool(raw.get("enabled", False))
        default_provider = os.getenv(
            "ONEIRIC_AUTH_DEFAULT_PROVIDER", raw.get("default_provider")
        )
        issuers_str = os.getenv("ONEIRIC_AUTH_TRUSTED_ISSUERS")
        if issuers_str is not None:
            trusted_issuers = [s.strip() for s in issuers_str.split(",") if s.strip()]
        else:
            trusted_issuers = list(raw.get("trusted_issuers", []))
        return cls(
            enabled=enabled,
            # No env var for this one: YAML value > model default.
            service_name=raw.get("service_name", "oneiric"),
            default_provider=default_provider,
            trusted_issuers=trusted_issuers,
            providers=dict(raw.get("providers", {})),
        )


def load_auth_config(
    cfg: OneiricMCPAuthConfig,
    *,
    provider_factories: dict[str, Callable[[dict[str, Any]], IdentityProvider]]
    | None = None,
) -> tuple[AuthConfig, dict[str, IdentityProvider]]:
    """Build mcp-common's AuthConfig + provider map from the resolved config.

    ``provider_factories`` maps provider name to a callable that turns the
    raw provider config dict into an ``IdentityProvider`` instance. When
    the operator configures auth, they wire ``provider_factories`` (in
    the production settings loader) to the actual provider constructors
    (e.g. ``{"mahavishnu-jwt": lambda c: JWTProvider(c["secret"])}``).
    """
    # ``service_name`` is hardcoded: ``OneiricMCPAuthConfig.service_name``
    # binds from YAML but is not consumed here yet.
    auth_config = AuthConfig(
        service_name="oneiric",
        enabled=cfg.enabled,
        default_provider=cfg.default_provider or "",
        trusted_issuers=cfg.trusted_issuers.copy(),
        identity_providers=(
            {name: IdentityProviderSpec(type="jwt") for name in provider_factories}
            if cfg.enabled and provider_factories
            else None
        ),
    )
    providers: dict[str, IdentityProvider] = {}
    if cfg.enabled:
        if not provider_factories:
            raise RuntimeError(
                "auth.enabled=True but no provider_factories supplied. "
                "Configure provider_factories in the production settings loader, "
                "or disable auth via auth.enabled=false. "
                "See docs/operations/oneiric-auth.md for setup details."
            )
        for name, factory in provider_factories.items():
            providers[name] = factory(cfg.providers.get(name, {}))
        # Fail-loud at startup if config is invalid (mcp-common's helper).
        validate_auth_config(auth_config)
    return auth_config, providers


__all__ = ["OneiricMCPAuthConfig", "load_auth_config", "load_yaml_auth_section"]
