"""Auth configuration for the oneiric FastMCP server.

Loads the ``auth:`` section from oneiric's YAML settings layers +
ONEIRIC_AUTH_* env vars and converts it into mcp-common's ``AuthConfig`` +
a map of ``IdentityProvider`` instances.

REQ-006: settings file with env-var override, per oneiric's existing
layered-config convention.

Plan 16 Task 5: the provider factory builder lives here (it used to be a
``{}``-returning stub in ``oneiric/cli/mcp.py``) so the CLI ``start``
command and ``scripts/launch_mcp.py`` wire the same providers. The only
factory is ``local_token`` — mcp-common's hashed loopback token registry.
:func:`load_auth_config` refuses to guess: every configured provider block
must carry an explicit ``type`` that ``IdentityProviderSpec`` accepts, the
configured names and the factory names must match exactly, and
``default_provider`` must name one of them.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, cast, get_args, get_type_hints

import yaml
from mcp_common.auth.config import AuthConfig
from mcp_common.auth.identity import IdentityProviderSpec, validate_auth_config
from mcp_common.auth.provider import IdentityProvider
from mcp_common.auth.providers.local_token import LocalTokenIdentityProvider
from pydantic import BaseModel, ConfigDict, Field

#: Name of the only provider Oneiric ships. It is also the ``type`` value
#: an operator writes under ``auth.providers.local_token``.
LOCAL_TOKEN_PROVIDER = "local_token"

#: Default location of the hashed token registry (expanded at build time).
DEFAULT_TOKENS_FILE = "~/.oneiric/auth/tokens.json"

# Keys a ``local_token`` provider block may carry. Anything else is a
# config error: silently ignoring an operator's key (``token_file`` vs
# ``tokens_file``) would start the server against the default registry.
_LOCAL_TOKEN_KEYS = frozenset({"type", "tokens_file"})

# Static view of the ``type`` values ``IdentityProviderSpec`` accepts. The
# runtime authority is :func:`_supported_provider_types`, which reads the
# Literal off the installed mcp-common; this alias only tells the type
# checker that :func:`_validate_provider_blocks` already checked the value.
_ProviderType = Literal["jwt", "oauth", "anthropic", "local_token"]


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


def _build_local_token_provider(raw: dict[str, Any]) -> IdentityProvider:
    """Build the loopback hashed-token provider from its config block.

    The constructor performs no I/O: a missing ``tokens_file`` starts the
    server and rejects every token until one is minted. ``tokens_file`` is
    ``~``-expanded here so the provider never resolves a literal ``~``.
    """
    unknown = sorted(set(raw) - _LOCAL_TOKEN_KEYS)
    if unknown:
        raise ValueError(
            f"auth.providers.{LOCAL_TOKEN_PROVIDER} has unknown keys "
            f"{unknown}; only {sorted(_LOCAL_TOKEN_KEYS)} are supported."
        )
    provider_type = raw.get("type")
    if provider_type != LOCAL_TOKEN_PROVIDER:
        raise ValueError(
            f"auth.providers.{LOCAL_TOKEN_PROVIDER}.type must be "
            f"{LOCAL_TOKEN_PROVIDER!r} (got {provider_type!r})."
        )
    tokens_file = raw.get("tokens_file", DEFAULT_TOKENS_FILE)
    if not isinstance(tokens_file, str):
        raise TypeError(
            f"auth.providers.{LOCAL_TOKEN_PROVIDER}.tokens_file must be a "
            f"string path (got {type(tokens_file).__name__})."
        )
    return LocalTokenIdentityProvider(
        name=LOCAL_TOKEN_PROVIDER,
        tokens_file=Path(tokens_file).expanduser(),
    )


def build_provider_factories() -> dict[
    str, Callable[[dict[str, Any]], IdentityProvider]
]:
    """Return the provider factory map wired into :func:`load_auth_config`.

    One entry per provider Oneiric ships. Each factory turns the raw
    ``auth.providers.<name>`` block into an ``IdentityProvider`` and raises
    ``ValueError`` on a block it cannot honour, so a typo never degrades to
    a silently-defaulted provider.
    """
    return {LOCAL_TOKEN_PROVIDER: _build_local_token_provider}


def _supported_provider_types() -> tuple[str, ...]:
    """Return the ``type`` values ``IdentityProviderSpec`` accepts."""
    return get_args(get_type_hints(IdentityProviderSpec)["type"])


def _validate_provider_blocks(
    cfg: OneiricMCPAuthConfig,
    provider_factories: dict[str, Callable[[dict[str, Any]], IdentityProvider]],
) -> dict[str, str]:
    """Validate ``cfg.providers`` against the factories; return name -> type.

    Raises ``TypeError`` when a block is not a mapping, and ``ValueError``
    when a block omits ``type``, carries a ``type`` ``IdentityProviderSpec``
    does not accept, names a provider with no factory, leaves a factory
    without a config block, or points ``default_provider`` at an
    unconfigured provider.
    """
    allowed_types = _supported_provider_types()
    provider_types: dict[str, str] = {}
    for name, raw in cfg.providers.items():
        if not isinstance(raw, dict):
            raise TypeError(
                f"auth.providers.{name} must be a mapping (got {type(raw).__name__})."
            )
        if name not in provider_factories:
            raise ValueError(
                f"auth.providers.{name} has no provider factory; known "
                f"providers: {sorted(provider_factories)}."
            )
        provider_type = raw.get("type")
        if not isinstance(provider_type, str) or not provider_type:
            raise ValueError(
                f"auth.providers.{name} must set 'type' to one of "
                f"{list(allowed_types)}."
            )
        if provider_type not in allowed_types:
            raise ValueError(
                f"auth.providers.{name}.type={provider_type!r} is not one of "
                f"{list(allowed_types)}."
            )
        provider_types[name] = provider_type
    unconfigured = sorted(set(provider_factories) - set(cfg.providers))
    if unconfigured:
        raise ValueError(
            f"provider factories {unconfigured} have no auth.providers.<name> "
            "config block; every provider must declare its type."
        )
    if cfg.default_provider and cfg.default_provider not in provider_types:
        raise ValueError(
            f"auth.default_provider={cfg.default_provider!r} is not a "
            f"configured provider: {sorted(provider_types)}."
        )
    return provider_types


def load_auth_config(
    cfg: OneiricMCPAuthConfig,
    *,
    provider_factories: dict[str, Callable[[dict[str, Any]], IdentityProvider]]
    | None = None,
) -> tuple[AuthConfig, dict[str, IdentityProvider]]:
    """Build mcp-common's AuthConfig + provider map from the resolved config.

    ``provider_factories`` maps provider name to a callable that turns the
    raw provider config dict into an ``IdentityProvider`` instance;
    :func:`build_provider_factories` supplies Oneiric's. With auth enabled
    the configured blocks and the factories must match exactly, each block
    must declare a ``type`` ``IdentityProviderSpec`` accepts, and
    ``cfg.service_name`` becomes ``AuthConfig.service_name``. Auth disabled
    returns an empty provider map — ``build_mcp_server`` then refuses to
    start, because Oneiric no longer serves without auth.
    """
    if not cfg.enabled:
        return (
            AuthConfig(
                service_name=cfg.service_name,
                enabled=False,
                default_provider=cfg.default_provider or "",
                trusted_issuers=cfg.trusted_issuers.copy(),
                identity_providers=None,
            ),
            {},
        )
    if not provider_factories:
        raise RuntimeError(
            "auth.enabled=True but no provider_factories supplied. "
            "Configure provider_factories in the production settings loader, "
            "or disable auth via auth.enabled=false. "
            "See docs/operations/oneiric-auth.md for setup details."
        )
    provider_types = _validate_provider_blocks(cfg, provider_factories)
    auth_config = AuthConfig(
        service_name=cfg.service_name,
        enabled=True,
        default_provider=cfg.default_provider or "",
        trusted_issuers=cfg.trusted_issuers.copy(),
        identity_providers={
            name: IdentityProviderSpec(type=cast(_ProviderType, provider_type))
            for name, provider_type in provider_types.items()
        },
    )
    # Fail-loud at startup if config is invalid (mcp-common's helper).
    validate_auth_config(auth_config)
    providers = {
        name: provider_factories[name](cfg.providers[name]) for name in provider_types
    }
    return auth_config, providers


__all__ = [
    "DEFAULT_TOKENS_FILE",
    "LOCAL_TOKEN_PROVIDER",
    "OneiricMCPAuthConfig",
    "build_provider_factories",
    "load_auth_config",
    "load_yaml_auth_section",
]
