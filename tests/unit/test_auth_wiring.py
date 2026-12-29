"""Plan 16 Task 5 — provider wiring, explicit tool classification, fail-fast start.

Covers the three contracts the task introduces:

* :func:`oneiric.mcp.config.build_provider_factories` wires mcp-common's
  ``LocalTokenIdentityProvider`` and :func:`oneiric.mcp.config.load_auth_config`
  refuses to guess (missing ``type``, unknown provider name, unknown key,
  ``default_provider`` pointing at nothing).
* ``build_mcp_server`` refuses to start with auth disabled, and separately
  with auth enabled but no providers — each message naming the config files.
* Every ``@require_auth`` decorator states its own literal
  ``allow_anonymous``: ``True`` everywhere except ``oneiric_report_runtime``.
  ``allow_anonymous=True`` is not a bypass — a presented principal's exact
  ``Permission`` is still enforced.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_common.auth.context import seed_principal
from mcp_common.auth.exceptions import (
    AuthenticationRequiredError,
    InsufficientPermissionError,
    TokenInvalidError,
)
from mcp_common.auth.permissions import Permission
from mcp_common.auth.principal import Principal
from mcp_common.auth.providers.local_token import LocalTokenIdentityProvider
from mcp_common.fastmcp import FastMCP
from mcp_common.health.feed import HealthFeedState

import oneiric.mcp.server as server_module
from oneiric.mcp.adapter_registry import OneiricAdapterRegistry
from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    build_provider_factories,
    load_auth_config,
)
from oneiric.mcp.server import build_mcp_server
from oneiric.mcp.store import SubstrateStore

# The classification snapshot is scoped to the decorated Oneiric substrate /
# scheduler / adapter / health tools. Tools registered through
# ``mcp_common.agents_tools`` carry no ``@require_auth`` decorator at all and
# therefore stay anonymous.
_READ_TOOLS = (
    "oneiric_read_settings",
    "oneiric_read_context",
    "oneiric_read_progress",
    "oneiric_get_contract_info",
    "oneiric_get_adapter",
    "oneiric_list_adapters",
    "oneiric_list_adapter_versions",
    "oneiric_validate_adapter",
    "oneiric_get_adapter_health",
    "oneiric_get_health",
)
_WRITE_TOOLS = (
    "oneiric_write_settings",
    "oneiric_write_context",
    "oneiric_write_progress",
    "oneiric_schedule_task",
    "oneiric_store_adapter",
    "oneiric_report_runtime",
)
_FAIL_CLOSED_TOOL = "oneiric_report_runtime"
_CONFIG_PATHS = ("~/.config/oneiric/local.yaml", "settings/oneiric.yaml")


class _StubProcessor:
    """Scheduler processor stub — ``build_mcp_server`` requires one."""

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"run_id": "run-1", "workflow": payload.get("workflow")}


def _auth_config(tokens_file: Path, **overrides: Any) -> OneiricMCPAuthConfig:
    """Enabled local-token config pointing at ``tokens_file``."""
    fields: dict[str, Any] = {
        "enabled": True,
        "service_name": "oneiric",
        "default_provider": "local_token",
        "trusted_issuers": ["oneiric-local"],
        "providers": {
            "local_token": {"type": "local_token", "tokens_file": str(tokens_file)}
        },
    }
    fields.update(overrides)
    return OneiricMCPAuthConfig(**fields)


def _build(tmp_path: Path) -> FastMCP:
    """Build a server with auth enabled and a tokens file that does not exist."""
    auth_config, providers = load_auth_config(
        _auth_config(tmp_path / "tokens.json"),
        provider_factories=build_provider_factories(),
    )
    return build_mcp_server(
        SimpleNamespace(name="oneiric-test"),
        auth_config=auth_config,
        providers=providers,
        store=SubstrateStore(root=tmp_path / "substrate"),
        processor=_StubProcessor(),
        health_feeds={
            name: HealthFeedState(ingester_running=True)
            for name in ("settings", "context", "progress", "runtime_registry")
        },
        adapter_registry=OneiricAdapterRegistry(root=tmp_path / "registry"),
    )


async def _tool(mcp: FastMCP, name: str) -> Any:
    tool = await mcp.get_tool(name)
    return tool.fn


@contextlib.contextmanager
def _principal(*permissions: Permission) -> Iterator[None]:
    """Seed a Principal with exactly ``permissions`` for the block's duration."""
    token = seed_principal(
        Principal(
            issuer="oneiric-local",
            subject="test-component",
            permissions=frozenset(permissions),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            raw_claims={},
        )
    )
    try:
        yield
    finally:
        token.var.reset(token)


def _load_launch_module() -> Any:
    """Import ``scripts/launch_mcp.py`` (not an importable package module)."""
    path = Path(__file__).resolve().parents[2] / "scripts" / "launch_mcp.py"
    spec = importlib.util.spec_from_file_location("oneiric_launch_mcp", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_build_mcp_server_refuses_auth_disabled_and_empty_providers_separately(
    tmp_path: Path,
) -> None:
    """Disabled auth and empty providers are two distinct, named failures."""
    disabled_auth, disabled_providers = load_auth_config(
        OneiricMCPAuthConfig(enabled=False)
    )
    with pytest.raises(RuntimeError) as disabled_exc:
        build_mcp_server(
            SimpleNamespace(name="oneiric-test"),
            auth_config=disabled_auth,
            providers=disabled_providers,
            store=SubstrateStore(root=tmp_path / "substrate"),
            processor=_StubProcessor(),
        )
    disabled_message = str(disabled_exc.value)
    assert "auth" in disabled_message.lower()
    for path in _CONFIG_PATHS:
        assert path in disabled_message

    enabled_auth, _providers = load_auth_config(
        _auth_config(tmp_path / "tokens.json"),
        provider_factories=build_provider_factories(),
    )
    with pytest.raises(RuntimeError) as empty_exc:
        build_mcp_server(
            SimpleNamespace(name="oneiric-test"),
            auth_config=enabled_auth,
            providers={},
            store=SubstrateStore(root=tmp_path / "substrate"),
            processor=_StubProcessor(),
        )
    empty_message = str(empty_exc.value)
    assert "providers" in empty_message.lower()
    for path in _CONFIG_PATHS:
        assert path in empty_message


def test_load_auth_config_requires_configured_type_and_rejects_unknowns(
    tmp_path: Path,
) -> None:
    """A provider block must declare a known ``type`` and a known name."""
    factories = build_provider_factories()
    tokens_file = tmp_path / "tokens.json"

    no_type = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="local_token",
        trusted_issuers=["oneiric-local"],
        providers={"local_token": {"tokens_file": str(tokens_file)}},
    )
    with pytest.raises(ValueError, match="type"):
        load_auth_config(no_type, provider_factories=factories)

    unknown_name = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="typo",
        trusted_issuers=["oneiric-local"],
        providers={"typo": {"type": "local_token", "tokens_file": str(tokens_file)}},
    )
    with pytest.raises(ValueError, match="typo"):
        load_auth_config(unknown_name, provider_factories=factories)

    unknown_type = _auth_config(tokens_file)
    unknown_type.providers["local_token"]["type"] = "not-a-provider"
    with pytest.raises(ValueError, match="not-a-provider"):
        load_auth_config(unknown_type, provider_factories=factories)

    unconfigured_factory = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        trusted_issuers=["oneiric-local"],
        providers={},
    )
    with pytest.raises(ValueError, match="local_token"):
        load_auth_config(unconfigured_factory, provider_factories=factories)

    bad_default = _auth_config(tokens_file, default_provider="jwt")
    with pytest.raises(ValueError, match="default_provider"):
        load_auth_config(bad_default, provider_factories=factories)


def test_load_auth_config_uses_local_token_provider_and_expands_tokens_file(
    tmp_path: Path,
) -> None:
    """The configured ``local_token`` block builds the hashed-token provider."""
    cfg = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="local_token",
        trusted_issuers=["oneiric-local"],
        providers={"local_token": {"type": "local_token", "tokens_file": "~/t.json"}},
    )
    auth_cfg, providers = load_auth_config(
        cfg, provider_factories=build_provider_factories()
    )
    assert auth_cfg.service_name == "oneiric"
    assert auth_cfg.identity_providers is not None
    assert auth_cfg.identity_providers["local_token"].type == "local_token"
    provider = providers["local_token"]
    assert isinstance(provider, LocalTokenIdentityProvider)
    # mcp-common 0.40.0 keeps the path private (``_tokens_file``); the
    # contract under test is that ``~`` was expanded, not the attribute name.
    assert provider._tokens_file == Path("~/t.json").expanduser()

    bad = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="local_token",
        trusted_issuers=["oneiric-local"],
        providers={"local_token": {"type": "local_token", "token_file": "~/t.json"}},
    )
    with pytest.raises(ValueError, match="token_file"):
        load_auth_config(bad, provider_factories=build_provider_factories())

    # A block with no tokens_file falls back to the documented default.
    default_cfg = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="local_token",
        trusted_issuers=["oneiric-local"],
        providers={"local_token": {"type": "local_token"}},
    )
    _auth, default_providers = load_auth_config(
        default_cfg, provider_factories=build_provider_factories()
    )
    assert (
        default_providers["local_token"]._tokens_file
        == Path("~/.oneiric/auth/tokens.json").expanduser()
    )
    assert tmp_path.exists()  # fixture sanity: no token file was written


def test_launch_build_server_uses_factories_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launchd wrapper wires the same factories and honours the env var."""
    launch_mcp = _load_launch_module()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()

    import oneiric.cli.mcp as cli_mcp

    raw = {
        "enabled": True,
        "service_name": "oneiric",
        "default_provider": "local_token",
        "trusted_issuers": ["oneiric-local"],
        "providers": {
            "local_token": {
                "type": "local_token",
                "tokens_file": str(tmp_path / "tokens.json"),
            }
        },
    }
    monkeypatch.setattr(
        cli_mcp,
        "_load_auth_from_settings",
        lambda: OneiricMCPAuthConfig.from_env(raw),
    )
    monkeypatch.delenv("ONEIRIC_AUTH_ENABLED", raising=False)

    server = launch_mcp.build_server()
    assert isinstance(server, FastMCP)

    # The env var overrides YAML: auth disabled -> startup refuses.
    monkeypatch.setenv("ONEIRIC_AUTH_ENABLED", "false")
    with pytest.raises(RuntimeError, match="auth"):
        launch_mcp.build_server()


async def test_server_starts_with_missing_tokens_file_and_rejects_unknown_token(
    tmp_path: Path,
) -> None:
    """A missing registry starts the server and rejects every token."""
    tokens_file = tmp_path / "absent" / "tokens.json"
    auth_config, providers = load_auth_config(
        _auth_config(tokens_file),
        provider_factories=build_provider_factories(),
    )
    assert not tokens_file.exists()

    mcp = build_mcp_server(
        SimpleNamespace(name="oneiric-test"),
        auth_config=auth_config,
        providers=providers,
        store=SubstrateStore(root=tmp_path / "substrate"),
        processor=_StubProcessor(),
        adapter_registry=OneiricAdapterRegistry(root=tmp_path / "registry"),
    )
    assert isinstance(mcp, FastMCP)
    assert not tokens_file.exists()  # constructing the provider did no I/O

    with pytest.raises(TokenInvalidError):
        await providers["local_token"].verify_token("onr_unknown_not-a-real-token")


def test_tool_classification_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every decorated tool declares a literal, correct auth classification."""
    recorded: list[tuple[str, Permission, bool]] = []

    def _recording_require_auth(
        permission: Permission = Permission.READ,
        *,
        allow_anonymous: bool = False,
        audit_logger: Any = None,
        service_name: str,
    ) -> Any:
        def decorator(func: Any) -> Any:
            recorded.append((func.__name__, permission, allow_anonymous))
            return func

        return decorator

    monkeypatch.setattr(server_module, "require_auth", _recording_require_auth)
    _build(tmp_path)

    by_name = {
        name: (permission, anonymous) for name, permission, anonymous in recorded
    }
    assert set(by_name) == {*_READ_TOOLS, *_WRITE_TOOLS}
    fail_closed = sorted(name for name, (_, anon) in by_name.items() if not anon)
    assert fail_closed == [_FAIL_CLOSED_TOOL]
    for name in _READ_TOOLS:
        assert by_name[name] == (Permission.READ, True), name
    for name in _WRITE_TOOLS:
        permission, anonymous = by_name[name]
        assert permission is Permission.WRITE, name
        assert anonymous is (name != _FAIL_CLOSED_TOOL), name


async def test_read_and_write_tools_allow_anonymous_but_enforce_present_principal_permissions(
    tmp_path: Path,
) -> None:
    """Anonymous is allowed per tool; a presented principal is still checked."""
    mcp = _build(tmp_path)
    read_settings = await _tool(mcp, "oneiric_read_settings")
    write_settings = await _tool(mcp, "oneiric_write_settings")
    report_runtime = await _tool(mcp, "oneiric_report_runtime")
    report_kwargs = {
        "domain": "adapter",
        "key": "cache",
        "provider": "memory",
        "runtime_facts": {"version": "1.0.0"},
        "caller_component": "test",
    }

    # No principal: reads and non-report writes proceed, the report is refused.
    assert (await read_settings())["current"] is None
    assert (await write_settings(version="v1"))["version"] == "v1"
    with pytest.raises(AuthenticationRequiredError):
        await report_runtime(**report_kwargs)

    # A write-only principal cannot read: allow_anonymous=True is not a bypass.
    with _principal(Permission.WRITE), pytest.raises(InsufficientPermissionError):
        await read_settings()

    # A read-only principal cannot report (WRITE), and the report stays
    # fail-closed for anonymous callers.
    with _principal(Permission.READ), pytest.raises(InsufficientPermissionError):
        await report_runtime(**report_kwargs)

    # A principal holding the exact permission succeeds on both tools.
    with _principal(Permission.READ, Permission.WRITE):
        assert (await read_settings())["current"] is not None
        assert (await write_settings(version="v2"))["version"] == "v2"
