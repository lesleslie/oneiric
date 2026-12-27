"""Unit tests for ``oneiric.mcp.catalog_sync`` — builtin catalog seeding.

Plan #16 Task 6: the builtin adapter catalog is derived from
``builtin_adapter_metadata()`` (dotted factory paths, JSON-primitive
metadata, unique ``(domain, key, provider)`` ids), seeding is idempotent
and upsert-only, a corrupt registry is never overwritten, and
``build_mcp_server`` never fails boot because of seeding.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_common.auth.context import seed_principal
from mcp_common.auth.permissions import Permission
from mcp_common.auth.principal import Principal

from oneiric.adapters.metadata import AdapterMetadata
from oneiric.core.security import split_import_path
from oneiric.mcp import catalog_sync
from oneiric.mcp.adapter_registry import (
    AdapterRegistryCorruptError,
    OneiricAdapterRegistry,
    _import_factory,
)
from oneiric.mcp.catalog_sync import builtin_catalog_entries, sync_builtin_catalog
from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    build_provider_factories,
    load_auth_config,
)
from oneiric.mcp.server import build_mcp_server
from oneiric.mcp.store import SubstrateStore

REGISTRY_FILENAME = "adapter_registry.json"


class _StubProcessor:
    """Minimal scheduler processor — ``build_mcp_server`` refuses to start without one."""

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"run_id": "run-test", "results": {"ok": True}}


def _auth(tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    """Auth-enabled local-token config; the tokens file never has to exist."""
    cfg = OneiricMCPAuthConfig(
        enabled=True,
        service_name="oneiric",
        default_provider="local_token",
        trusted_issuers=["oneiric-local"],
        providers={
            "local_token": {
                "type": "local_token",
                "tokens_file": str(tmp_path / "tokens.json"),
            }
        },
    )
    return load_auth_config(cfg, provider_factories=build_provider_factories())


def _build_server(tmp_path: Path, *, registry: OneiricAdapterRegistry) -> Any:
    """Build a server around *registry* with seeding left at its default (on)."""
    auth_config, providers = _auth(tmp_path)
    return build_mcp_server(
        SimpleNamespace(name="oneiric"),
        auth_config=auth_config,
        providers=providers,
        store=SubstrateStore(root=tmp_path / "substrate"),
        processor=_StubProcessor(),
        adapter_registry=registry,
    )


def _write_principal() -> Principal:
    """Principal whose subject matches the ``caller_component`` used below."""
    return Principal(
        issuer="test",
        subject="crackerjack",
        permissions=frozenset({Permission.READ, Permission.WRITE}),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        raw_claims={},
    )


def _read_registry(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / REGISTRY_FILENAME).read_text())


async def test_sync_builtin_catalog_is_idempotent_and_uses_dynamic_count(
    tmp_path: Path,
) -> None:
    registry = OneiricAdapterRegistry(root=tmp_path)
    entries = builtin_catalog_entries()
    expected = len(entries)
    assert expected >= 58  # 59 before bifrost removal (2026-12-27)

    first = sync_builtin_catalog(registry)
    second = sync_builtin_catalog(registry)

    assert first == (expected, 0)
    assert second == (0, 0)
    data = _read_registry(tmp_path)
    assert len(data) == expected
    assert all(v["origin"] == "builtin" for v in data.values())
    sample = next(iter(data.values()))
    assert "." in sample["factory_path"]
    assert ":" not in sample["factory_path"]
    assert " " not in sample["factory_path"]
    assert sample["metadata"]["category"] == sample["key"]
    # JSON primitives only — no callable/class objects survive serialization.
    assert json.loads(json.dumps(sample["metadata"])) == sample["metadata"]


def test_builtin_factory_path_strips_space_after_colon() -> None:
    """``module: Class`` and ``module:Class`` both normalize to ``module.Class``."""
    entries = builtin_catalog_entries()
    local = next(
        e for e in entries if e["key"] == "storage" and e["provider"] == "local"
    )

    # metadata for storage/local declares
    # 'oneiric.adapters.storage.local: LocalStorageAdapter'
    assert local["factory_path"] == "oneiric.adapters.storage.local.LocalStorageAdapter"
    module_path, attr = split_import_path(local["factory_path"])
    assert module_path == "oneiric.adapters.storage.local"
    assert attr == "LocalStorageAdapter"
    _module, factory = _import_factory(local["factory_path"])
    assert factory.__name__ == "LocalStorageAdapter"

    settings_model = local["metadata"]["settings_model"]
    assert settings_model == "oneiric.adapters.storage.local.LocalStorageSettings"
    assert " " not in settings_model
    assert ":" not in settings_model


async def test_list_adapters_category_filter_finds_seeded_builtins(
    tmp_path: Path,
) -> None:
    registry = OneiricAdapterRegistry(root=tmp_path)
    sync_builtin_catalog(registry)

    cache = await registry.list_adapters_async(category="cache")

    assert len(cache) > 0
    assert {a["domain"] for a in cache} == {"adapter"}
    assert all(a["metadata"]["category"] == "cache" for a in cache)
    assert all(a["origin"] == "builtin" for a in cache)


async def test_reseed_after_restart_preserves_facts_origin_reported_by_and_user_entries(
    tmp_path: Path,
) -> None:
    registry = OneiricAdapterRegistry(root=tmp_path)
    sync_builtin_catalog(registry)

    adapter_id, created, _count = await registry.record_runtime_facts_async(
        domain="adapter",
        key="cache",
        provider="memory",
        runtime_facts={"tools": 3},
        caller_component="mahavishnu",
    )
    assert adapter_id == "adapter:cache:memory"
    assert created is False  # the builtin already existed
    health = await registry.check_adapter_health_async(
        domain="adapter", key="cache", provider="memory"
    )
    assert health["healthy"] is True

    await registry.store_adapter_async(
        domain="custom",
        key="thing",
        provider="thing",
        version="1.0.0",
        factory_path="oneiric.adapters.cache.memory.MemoryCacheAdapter",
        config={"user": True},
        dependencies=[],
        capabilities=["read"],
        metadata={"note": "user"},
    )
    await registry.record_runtime_facts_async(
        domain="engine",
        key="prefect",
        provider="prefect",
        runtime_facts={"workers": 2},
        caller_component="mahavishnu",
    )

    # Restart: a brand-new instance over the same root, then re-seed.
    restarted = OneiricAdapterRegistry(root=tmp_path)
    assert sync_builtin_catalog(restarted) == (0, 0)

    data = _read_registry(tmp_path)
    builtin = data["adapter:cache:memory"]
    assert builtin["origin"] == "builtin"
    assert builtin["runtime_facts"] == {"tools": 3}
    assert builtin["runtime_reported_at"]
    assert builtin["reported_by"] == "mahavishnu"
    assert builtin["health_status"] == "healthy"
    assert builtin["last_health_check"]

    custom = data["custom:thing:thing"]
    assert custom["origin"] == "stored"
    assert custom["config"] == {"user": True}
    assert custom["metadata"] == {"note": "user"}

    reported = data["engine:prefect:prefect"]
    assert reported["origin"] == "reported"
    assert reported["reported_by"] == "mahavishnu"
    assert reported["runtime_facts"] == {"workers": 2}


async def test_legacy_record_without_origin_becomes_builtin_on_sync(
    tmp_path: Path,
) -> None:
    """A pre-task record (no ``origin`` key) for a builtin id normalizes."""
    legacy = {
        "adapter:cache:memory": {
            "domain": "adapter",
            "key": "cache",
            "provider": "memory",
            "version": "0.9.0",
            "factory_path": "oneiric.adapters.cache.memory:MemoryCacheAdapter",
            "config": {"legacy": True},
            "dependencies": [],
            "capabilities": ["kv"],
            "metadata": {"user_extra": "keep"},
            "env": None,
            "version_history": [],
            "health_status": "unknown",
            "last_health_check": None,
            "runtime_facts": {},
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
    }
    (tmp_path / REGISTRY_FILENAME).write_text(json.dumps(legacy))

    registry = OneiricAdapterRegistry(root=tmp_path)
    created, updated = sync_builtin_catalog(registry)

    assert created == len(builtin_catalog_entries()) - 1
    assert updated >= 1
    record = _read_registry(tmp_path)["adapter:cache:memory"]
    assert record["origin"] == "builtin"
    # declared fields updated ...
    assert record["factory_path"] == "oneiric.adapters.cache.memory.MemoryCacheAdapter"
    assert record["metadata"]["category"] == "cache"
    # ... user state preserved
    assert record["config"] == {"legacy": True}
    assert record["metadata"]["user_extra"] == "keep"
    assert record["created_at"] == "2026-01-01T00:00:00+00:00"


def test_corrupt_registry_starts_but_never_overwrites_and_report_fails(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    registry_path = tmp_path / REGISTRY_FILENAME
    registry_path.write_text("{not json")
    registry = OneiricAdapterRegistry(root=tmp_path)  # construction must succeed

    with caplog.at_level(logging.WARNING):
        assert sync_builtin_catalog(registry) == (0, 0)
    assert registry_path.read_text() == "{not json"

    with pytest.raises(AdapterRegistryCorruptError):
        asyncio.run(
            registry.record_runtime_facts_async(
                domain="component",
                key="crackerjack",
                provider="crackerjack",
                runtime_facts={"tools": 1},
                caller_component="crackerjack",
            )
        )
    assert registry_path.read_text() == "{not json"

    # Boot still works around the corrupt file.
    assert _build_server(tmp_path, registry=registry).name == "oneiric"
    assert registry_path.read_text() == "{not json"


def test_malformed_entry_among_valid_entries_is_skipped_with_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Only an unparseable/non-dict *document* is corrupt; one bad entry is not."""
    payload = {
        "adapter:cache:memory": {
            "domain": "adapter",
            "key": "cache",
            "provider": "memory",
            "version": "1.0.0",
            "factory_path": "oneiric.adapters.cache.memory.MemoryCacheAdapter",
        },
        "broken:entry:here": {"key": "no-domain-or-provider"},
        "not-a-dict": "scalar",
    }
    (tmp_path / REGISTRY_FILENAME).write_text(json.dumps(payload))

    with caplog.at_level(logging.WARNING):
        registry = OneiricAdapterRegistry(root=tmp_path)

    assert registry._corrupt_error is None
    assert "broken:entry:here" not in registry._adapters
    assert "not-a-dict" not in registry._adapters
    assert "adapter:cache:memory" in registry._adapters
    assert any("malformed" in record.getMessage() for record in caplog.records)


def test_build_mcp_server_with_corrupt_registry_starts_and_reports_persist_failed(
    tmp_path: Path,
) -> None:
    registry_path = tmp_path / REGISTRY_FILENAME
    registry_path.write_text("{oops")
    registry = OneiricAdapterRegistry(root=tmp_path)
    mcp = _build_server(tmp_path, registry=registry)

    async def _call() -> dict[str, Any]:
        tool = await mcp.get_tool("oneiric_report_runtime")
        return await tool.fn(
            domain="component",
            key="crackerjack",
            provider="crackerjack",
            runtime_facts={"tools": 3},
            caller_component="crackerjack",
        )

    token = seed_principal(_write_principal())
    try:
        result = asyncio.run(_call())
    finally:
        token.var.reset(token)

    assert result["success"] is False
    assert result["error"] == "persist_failed"
    assert registry_path.read_text() == "{oops"


async def test_sync_declared_does_not_overwrite_corrupt_registry(
    tmp_path: Path,
) -> None:
    """A non-dict top-level document is corrupt too."""
    registry_path = tmp_path / REGISTRY_FILENAME
    registry_path.write_text("[1, 2, 3]")
    registry = OneiricAdapterRegistry(root=tmp_path)

    assert sync_builtin_catalog(registry) == (0, 0)
    assert registry_path.read_text() == "[1, 2, 3]"

    with pytest.raises(AdapterRegistryCorruptError):
        await registry.record_runtime_facts_async(
            domain="component",
            key="session-buddy",
            provider="session-buddy",
            runtime_facts={"tools": 1},
            caller_component="session-buddy",
        )
    assert registry_path.read_text() == "[1, 2, 3]"


async def test_seed_then_report_same_instance_reloads_and_keeps_builtins(
    tmp_path: Path,
) -> None:
    registry = OneiricAdapterRegistry(root=tmp_path)
    sync_builtin_catalog(registry)

    adapter_id, created, count = await registry.record_runtime_facts_async(
        domain="component",
        key="session-buddy",
        provider="session-buddy",
        runtime_facts={"tools": 7},
        caller_component="session-buddy",
    )

    assert adapter_id == "component:session-buddy:session-buddy"
    assert created is True
    assert count == 1
    data = _read_registry(tmp_path)
    assert len(data) == len(builtin_catalog_entries()) + 1
    assert data[adapter_id]["origin"] == "reported"
    assert all(
        v["origin"] == "builtin" for k, v in data.items() if k.startswith("adapter:")
    )


async def test_concurrent_seed_and_report_do_not_lose_entries(
    tmp_path: Path,
) -> None:
    registry = OneiricAdapterRegistry(root=tmp_path)

    await asyncio.gather(
        asyncio.to_thread(sync_builtin_catalog, registry),
        registry.record_runtime_facts_async(
            domain="component",
            key="akosha",
            provider="akosha",
            runtime_facts={"a": 1},
            caller_component="akosha",
        ),
    )

    data = _read_registry(tmp_path)
    assert len(data) == len(builtin_catalog_entries()) + 1
    assert data["component:akosha:akosha"]["origin"] == "reported"
    assert all(
        v["origin"] == "builtin" for k, v in data.items() if k.startswith("adapter:")
    )


async def test_underivable_builtin_entries_skipped_with_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    good = AdapterMetadata(
        category="cache",
        provider="memory",
        factory="oneiric.adapters.cache.memory:MemoryCacheAdapter",
    )
    lambda_factory = AdapterMetadata(
        category="broken", provider="lambda", factory=lambda: None
    )
    bare_string = AdapterMetadata(
        category="broken", provider="bare", factory="NotAPath"
    )
    monkeypatch.setattr(
        catalog_sync,
        "builtin_adapter_metadata",
        lambda: [good, lambda_factory, bare_string],
    )

    with caplog.at_level(logging.WARNING):
        entries = builtin_catalog_entries()

    assert [(e["key"], e["provider"]) for e in entries] == [("cache", "memory")]
    warned = " ".join(record.getMessage() for record in caplog.records)
    assert "broken" in warned

    registry = OneiricAdapterRegistry(root=tmp_path)
    assert sync_builtin_catalog(registry) == (1, 0)
    assert list(_read_registry(tmp_path)) == ["adapter:cache:memory"]


def test_sync_builtin_catalog_failure_does_not_break_build_mcp_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def _boom(_registry: OneiricAdapterRegistry) -> tuple[int, int]:
        raise RuntimeError("seed exploded")

    monkeypatch.setattr(catalog_sync, "sync_builtin_catalog", _boom)
    registry = OneiricAdapterRegistry(root=tmp_path)

    mcp = _build_server(tmp_path, registry=registry)

    assert mcp.name == "oneiric"
    assert not (tmp_path / REGISTRY_FILENAME).exists()
