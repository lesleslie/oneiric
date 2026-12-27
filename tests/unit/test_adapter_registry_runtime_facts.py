"""Unit tests for OneiricAdapterRegistry runtime facts and provenance.

REQ-RCR-008: ``set_runtime_facts_async`` requires an existing catalog
entry; runtime_facts is sanitized server-side before persistence
(secret-shaped keys → "<redacted>", URL userinfo scrubbed,
redacted_secrets list attached).

Plan #16 Task 6: ``record_runtime_facts_async`` auto-registers a full
record with ``origin``/``reported_by``/``runtime_reported_at``
provenance, ``store_adapter_async`` marks new records ``origin="stored"``
and never touches runtime fields, and ``count_with_runtime_facts_async``
counts records with non-empty facts.

Plan #16 Task 7: the pure helpers behind the ``oneiric_report_runtime``
identity binding — the per-component ``(domain, key, provider)``
namespace allowlist and the canonical payload digest — are pinned here.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
from pathlib import Path

import pytest

from oneiric.mcp import server as oneiric_server
from oneiric.mcp.adapter_registry import (
    OneiricAdapterRegistry,
    _sanitize_runtime_facts,
)
from oneiric.mcp.catalog_sync import sync_builtin_catalog


class TestSanitizeRuntimeFacts:
    """Pure-function tests for the redaction helper (no I/O)."""

    def test_redacts_secret_shaped_keys(self) -> None:
        out = _sanitize_runtime_facts({"access_token": "sk-1234", "user": "alice"})
        assert out["access_token"] == "<redacted>"
        assert out["user"] == "alice"
        assert out["redacted_secrets"] == ["access_token"]

    def test_redacts_recursively_nested(self) -> None:
        out = _sanitize_runtime_facts({"nested": {"api_key": "k", "host": "h"}})
        assert out["nested"]["api_key"] == "<redacted>"
        assert out["nested"]["host"] == "h"
        assert "nested.api_key" in out["redacted_secrets"]

    def test_redacts_in_list_items(self) -> None:
        out = _sanitize_runtime_facts({"items": [{"password": "p"}, {"safe": "v"}]})
        assert out["items"][0]["password"] == "<redacted>"
        assert out["items"][1]["safe"] == "v"

    def test_scrubs_url_userinfo(self) -> None:
        out = _sanitize_runtime_facts({"endpoint": "https://u:p@example.com/x"})
        assert out["endpoint"] == "https://***@example.com/x"
        # No secret keys here, so redacted_secrets should NOT be set.
        assert "redacted_secrets" not in out

    def test_passes_through_non_secret_data(self) -> None:
        out = _sanitize_runtime_facts({"version": "1.0", "count": 42})
        assert out == {"version": "1.0", "count": 42}

    def test_returns_new_dict_does_not_mutate_input(self) -> None:
        original = {"token": "abc", "x": "y"}
        snapshot = dict(original)
        _sanitize_runtime_facts(original)
        assert original == snapshot


class TestSetRuntimeFactsAsync:
    """End-to-end behavior of OneiricAdapterRegistry.set_runtime_facts_async."""

    @pytest.mark.asyncio
    async def test_persists_runtime_facts_on_existing_adapter(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.store_adapter_async(
            domain="adapter",
            key="demo",
            provider="local",
            version="1.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=["read"],
            metadata={"category": "demo"},
        )
        adapter_id = await registry.set_runtime_facts_async(
            domain="adapter",
            key="demo",
            provider="local",
            runtime_facts={"healthy": True, "version": "1.0"},
        )
        assert adapter_id == "adapter:demo:local"
        record = await registry.get_adapter_async(
            domain="adapter", key="demo", provider="local"
        )
        assert record is not None
        assert record["runtime_facts"]["healthy"] is True

    @pytest.mark.asyncio
    async def test_raises_keyerror_when_adapter_missing(self, tmp_path: Path) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        with pytest.raises(KeyError, match="Adapter not found"):
            await registry.set_runtime_facts_async(
                domain="adapter",
                key="never",
                provider="local",
                runtime_facts={"x": 1},
            )

    @pytest.mark.asyncio
    async def test_sanitizes_runtime_facts_before_persistence(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.store_adapter_async(
            domain="adapter",
            key="svc",
            provider="local",
            version="1.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=[],
            metadata={},
        )
        await registry.set_runtime_facts_async(
            domain="adapter",
            key="svc",
            provider="local",
            runtime_facts={
                "access_token": "sk-secret",
                "endpoint": "https://u:p@example.com",
                "version": "1.0",
            },
        )
        record = await registry.get_adapter_async(
            domain="adapter", key="svc", provider="local"
        )
        assert record is not None
        rf = record["runtime_facts"]
        assert rf["access_token"] == "<redacted>"
        assert rf["endpoint"] == "https://***@example.com"
        assert rf["version"] == "1.0"
        assert rf["redacted_secrets"] == ["access_token"]

    @pytest.mark.asyncio
    async def test_to_dict_includes_runtime_facts_field(self, tmp_path: Path) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.store_adapter_async(
            domain="adapter",
            key="k",
            provider="local",
            version="1.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=[],
            metadata={},
        )
        record = await registry.get_adapter_async(
            domain="adapter", key="k", provider="local"
        )
        assert record is not None
        assert "runtime_facts" in record
        assert record["runtime_facts"] == {}


class TestRecordRuntimeFactsAsync:
    """Auto-register on report (Plan #16 Task 6)."""

    @pytest.mark.asyncio
    async def test_record_runtime_facts_auto_registers_full_record(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)

        adapter_id, created, count = await registry.record_runtime_facts_async(
            domain="component",
            key="crackerjack",
            provider="crackerjack",
            runtime_facts={"tools": 3},
            caller_component="crackerjack",
        )

        assert adapter_id == "component:crackerjack:crackerjack"
        assert created is True
        assert count == 1
        record = json.loads((tmp_path / "adapter_registry.json").read_text())[
            adapter_id
        ]
        assert record["origin"] == "reported"
        assert record["reported_by"] == "crackerjack"
        assert record["runtime_reported_at"]
        full = await registry.get_adapter_async(
            domain="component", key="crackerjack", provider="crackerjack"
        )
        assert full is not None
        # raw file omits schema_version/adapter_id; the API includes them
        assert {
            "schema_version",
            "adapter_id",
            "domain",
            "key",
            "provider",
            "version",
            "factory_path",
            "config",
            "dependencies",
            "capabilities",
            "metadata",
            "env",
            "created_at",
            "updated_at",
            "health_status",
            "last_health_check",
            "runtime_facts",
        }.issubset(full)

    @pytest.mark.asyncio
    async def test_second_report_preserves_origin_and_reported_by(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.record_runtime_facts_async(
            domain="component",
            key="akosha",
            provider="akosha",
            runtime_facts={"tools": 1},
            caller_component="akosha",
        )

        adapter_id, created, count = await registry.record_runtime_facts_async(
            domain="component",
            key="akosha",
            provider="akosha",
            runtime_facts={"tools": 2},
            caller_component="someone-else",
        )

        assert adapter_id == "component:akosha:akosha"
        assert created is False
        assert count == 1
        record = await registry.get_adapter_async(
            domain="component", key="akosha", provider="akosha"
        )
        assert record is not None
        assert record["origin"] == "reported"
        # reported_by is only set when previously empty
        assert record["reported_by"] == "akosha"
        assert record["runtime_facts"] == {"tools": 2}

    @pytest.mark.asyncio
    async def test_record_runtime_facts_sanitizes_before_persisting(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)

        await registry.record_runtime_facts_async(
            domain="component",
            key="session-buddy",
            provider="session-buddy",
            runtime_facts={"api_key": "sk-secret", "endpoint": "https://u:p@x/y"},
            caller_component="session-buddy",
        )

        record = await registry.get_adapter_async(
            domain="component", key="session-buddy", provider="session-buddy"
        )
        assert record is not None
        assert record["runtime_facts"]["api_key"] == "<redacted>"
        assert record["runtime_facts"]["endpoint"] == "https://***@x/y"
        assert record["runtime_facts"]["redacted_secrets"] == ["api_key"]

    @pytest.mark.asyncio
    async def test_concurrent_record_runtime_facts_do_not_lose_entries(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)

        results = await asyncio.wait_for(
            asyncio.gather(
                *[
                    registry.record_runtime_facts_async(
                        domain="component",
                        key=f"c{i}",
                        provider=f"c{i}",
                        runtime_facts={"i": i},
                        caller_component="x",
                    )
                    for i in range(20)
                ]
            ),
            timeout=10,
        )

        assert await registry.count_with_runtime_facts_async() == 20
        # counts are computed inside the lock
        assert sorted(r[2] for r in results) == list(range(1, 21))


class TestProvenance:
    """``origin`` / ``reported_by`` / ``runtime_reported_at`` provenance."""

    @pytest.mark.asyncio
    async def test_store_adapter_sets_origin_stored_and_update_preserves_runtime_fields(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.store_adapter_async(
            domain="adapter",
            key="demo",
            provider="local",
            version="1.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=["read"],
            metadata={},
        )
        stored = await registry.get_adapter_async(
            domain="adapter", key="demo", provider="local"
        )
        assert stored is not None
        assert stored["origin"] == "stored"
        assert stored["reported_by"] is None
        assert stored["runtime_reported_at"] is None

        await registry.record_runtime_facts_async(
            domain="adapter",
            key="demo",
            provider="local",
            runtime_facts={"tools": 2},
            caller_component="crackerjack",
        )
        await registry.store_adapter_async(
            domain="adapter",
            key="demo",
            provider="local",
            version="1.1.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=["read"],
            metadata={"changelog": "bump"},
        )

        updated = await registry.get_adapter_async(
            domain="adapter", key="demo", provider="local"
        )
        assert updated is not None
        assert updated["version"] == "1.1.0"
        assert updated["origin"] == "stored"
        assert updated["runtime_facts"] == {"tools": 2}
        assert updated["runtime_reported_at"]
        assert updated["reported_by"] == "crackerjack"

    @pytest.mark.asyncio
    async def test_set_runtime_facts_still_raises_and_store_adapter_cannot_touch_runtime_facts(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(KeyError):
            await OneiricAdapterRegistry(root=tmp_path).set_runtime_facts_async(
                domain="c", key="x", provider="x", runtime_facts={}
            )

        assert (
            "runtime_facts"
            not in inspect.signature(
                OneiricAdapterRegistry.store_adapter_async
            ).parameters
        )

        registry = OneiricAdapterRegistry(root=tmp_path)
        await registry.store_adapter_async(
            domain="adapter",
            key="demo",
            provider="local",
            version="1.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=[],
            metadata={},
        )
        await registry.record_runtime_facts_async(
            domain="adapter",
            key="demo",
            provider="local",
            runtime_facts={"tools": 5},
            caller_component="crackerjack",
        )
        before = await registry.get_adapter_async(
            domain="adapter", key="demo", provider="local"
        )
        assert before is not None
        reported_at = before["runtime_reported_at"]
        assert reported_at

        await registry.store_adapter_async(
            domain="adapter",
            key="demo",
            provider="local",
            version="2.0.0",
            factory_path="oneiric.adapters.demo:build",
            config={},
            dependencies=[],
            capabilities=[],
            metadata={},
        )

        after = await registry.get_adapter_async(
            domain="adapter", key="demo", provider="local"
        )
        assert after is not None
        assert after["version"] == "2.0.0"
        assert after["runtime_facts"] == {"tools": 5}
        assert after["runtime_reported_at"] == reported_at
        assert after["origin"] == "stored"

    @pytest.mark.asyncio
    async def test_count_with_runtime_facts_counts_non_empty_facts(
        self, tmp_path: Path
    ) -> None:
        registry = OneiricAdapterRegistry(root=tmp_path)
        sync_builtin_catalog(registry)
        assert await registry.count_with_runtime_facts_async() == 0

        await registry.record_runtime_facts_async(
            domain="component",
            key="crackerjack",
            provider="crackerjack",
            runtime_facts={"tools": 1},
            caller_component="crackerjack",
        )
        assert await registry.count_with_runtime_facts_async() == 1

        # an entry whose facts are empty does not count
        await registry.record_runtime_facts_async(
            domain="component",
            key="empty",
            provider="empty",
            runtime_facts={},
            caller_component="empty",
        )
        assert await registry.count_with_runtime_facts_async() == 1


class TestReportIdentityHelpers:
    """Plan #16 Task 7: pure helpers behind the report tool's identity binding."""

    @staticmethod
    def _allowed(caller_component: str, domain: str, key: str, provider: str) -> bool:
        return oneiric_server._report_namespace_allowed(
            caller_component=caller_component,
            domain=domain,
            key=key,
            provider=provider,
        )

    def test_mahavishnu_may_only_write_engine_ids_with_provider_equal_to_key(
        self,
    ) -> None:
        assert self._allowed("mahavishnu", "engine", "prefect", "prefect") is True
        assert self._allowed("mahavishnu", "engine", "prefect", "temporal") is False
        assert self._allowed("mahavishnu", "component", "prefect", "prefect") is False
        assert self._allowed("mahavishnu", "agent", "prefect", "prefect") is False

    def test_akosha_may_only_write_agent_ids_under_the_akosha_provider(self) -> None:
        assert self._allowed("akosha", "agent", "seer", "akosha") is True
        assert self._allowed("akosha", "agent", "seer", "other") is False
        assert self._allowed("akosha", "engine", "prefect", "prefect") is False
        assert self._allowed("akosha", "component", "akosha", "akosha") is False

    def test_session_buddy_and_crackerjack_may_only_write_their_component_id(
        self,
    ) -> None:
        for component in ("session-buddy", "crackerjack"):
            assert self._allowed(component, "component", component, component) is True
            assert self._allowed(component, "component", "other", component) is False
            assert self._allowed(component, "component", component, "other") is False
            assert self._allowed(component, "engine", component, component) is False

    def test_unknown_component_must_use_the_component_namespace(self) -> None:
        assert self._allowed("widget", "component", "widget", "widget") is True
        assert self._allowed("widget", "adapter", "widget", "widget") is False
        assert self._allowed("widget", "component", "other", "widget") is False
        assert self._allowed("widget", "component", "widget", "other") is False

    def test_canonical_payload_sha256_is_order_independent_and_12_hex(self) -> None:
        first = oneiric_server._canonical_payload_sha256(
            {"b": 1, "a": {"z": 2, "y": [1, 2]}}
        )
        second = oneiric_server._canonical_payload_sha256(
            {"a": {"y": [1, 2], "z": 2}, "b": 1}
        )
        expected = hashlib.sha256(b'{"a":{"y":[1,2],"z":2},"b":1}').hexdigest()[:12]

        assert first == second == expected
        assert len(first) == 12

    def test_canonical_payload_sha256_keeps_non_ascii_unescaped(self) -> None:
        facts = {"name": "ünïcode"}
        digest = oneiric_server._canonical_payload_sha256(facts)

        assert digest == hashlib.sha256('{"name":"ünïcode"}'.encode()).hexdigest()[:12]
        # Default separators/escaping would hash a different canonical string.
        assert (
            digest
            != hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()[
                :12
            ]
        )
