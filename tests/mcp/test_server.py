"""Tests for oneiric.mcp.server — build_mcp_server() + substrate tools.

Asserts behavior the user observes:
- auth is mandatory: ``build_mcp_server`` refuses to start without it
  (the fail-fast contract itself lives in tests/unit/test_auth_wiring.py)
- every tool except the catalog-mutating runtime write accepts anonymous
  callers by explicit classification; that one tool still requires auth
  (REQ-RCR-007)
- T7-T12: read/write substrate tools register, render payloads, write records,
  enforce input validation
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_common.auth.context import _principal_var
from mcp_common.auth.permissions import Permission
from mcp_common.auth.principal import Principal
from mcp_common.fastmcp import FastMCP
from mcp_common.health.feed import HealthFeedState
from pydantic import ValidationError

from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    build_provider_factories,
    load_auth_config,
)
from oneiric.mcp.server import build_mcp_server
from oneiric.mcp.store import SubstrateStore


class _StubConfig:
    """Minimal config that satisfies OneiricMCPConfig shape for tests."""

    def __init__(self, name: str = "oneiric"):
        self.name = name


class _FakeProcessor:
    """Scheduler processor stub — records each ``process(payload)`` call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append(payload)
        return {
            "workflow": payload["workflow"],
            "run_id": "run-xyz",
            "workflow_provider": payload.get("workflow_provider"),
            "metadata": payload.get("metadata") or {},
            "results": {"ok": True},
            "processed_at": "2026-09-16T22:00:00+00:00",
        }


def _seed_readwrite_principal() -> Any:
    """Seed a Principal with both READ+WRITE permissions for the duration of a test.

    Returns the contextvars Token so callers can ``_principal_var.reset(token)``
    after the test body to avoid leaking state across the event loop.
    """
    principal = Principal(
        issuer="test",
        subject="test-user",
        permissions=frozenset({Permission.READ, Permission.WRITE}),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        raw_claims={},
    )
    return _principal_var.set(principal)


def _load_auth(tmp_path: Any) -> tuple[Any, dict[str, Any]]:
    """Auth-enabled local-token config; the tokens file never has to exist.

    ``build_mcp_server`` refuses to start with auth disabled or with no
    providers, so every server built here is authenticated. The provider
    constructor performs no I/O, and no test here verifies a token.
    """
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


class TestBuildMcpServer:
    """Tests the contract, not the implementation.

    pr-test-analyzer flagged the original `_middleware` introspection as
    fragile (renames in FastMCP would break the tests for cosmetic reasons).
    These tests assert behavior the user observes: reads accept anonymous
    callers by explicit classification, and the runtime write tool does not.
    """

    def test_returns_fastmcp_instance(self, tmp_path) -> None:
        auth_config, providers = _load_auth(tmp_path)
        mcp = build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            processor=_FakeProcessor(),
            seed_builtin_catalog=False,
        )
        # fastmcp.FastMCP exposes a `.name` attribute.
        assert mcp.name == "oneiric"

    async def test_anonymous_reads_are_allowed(self, tmp_path) -> None:
        """Every tool except the runtime write is explicitly
        ``allow_anonymous=True``, with or without a Principal in scope.

        The loopback deployment model needs anonymous reads to work; the
        carve-out is the catalog-mutating write tool, which still requires
        auth — see the REQ-RCR-007 test below.
        """
        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        feeds = {"settings": HealthFeedState()}
        mcp = build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            store=store,
            processor=_FakeProcessor(),
            health_feeds=feeds,
            seed_builtin_catalog=False,
        )
        tool = next(
            t for t in await mcp.list_tools() if t.name == "oneiric_read_settings"
        )
        assert await tool.fn() is not None

    async def test_runtime_write_tool_still_requires_auth(self, tmp_path) -> None:
        """REQ-RCR-007: the one catalog-mutating write tool always
        requires auth.

        A read-only probe leaking to a malicious local process is an
        acceptable loopback risk; a write that poisons every component's
        runtime facts is not. That tool carries ``allow_anonymous=False``
        while every other tool carries ``True``, so an anonymous caller
        is refused here even though auth is enabled for the server.
        """
        from mcp_common.auth.exceptions import AuthenticationRequiredError

        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        feeds = {"settings": HealthFeedState()}
        mcp = build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            store=store,
            processor=_FakeProcessor(),
            health_feeds=feeds,
            seed_builtin_catalog=False,
        )
        tool = next(
            t for t in await mcp.list_tools() if t.name == "oneiric_report_runtime"
        )
        with pytest.raises(AuthenticationRequiredError):
            await tool.fn(
                domain="adapter",
                key="cache",
                provider="memory",
                runtime_facts={"version": "1.0.0"},
                caller_component="test",
            )


class TestSubstrateTools:
    """Tests for the 6 substrate MCP tools (T7-T12).

    The test builds a server with all 3 feeds (settings/context/progress)
    and exercises the read + write paths through the registered tools.
    Auth is enabled (the server refuses to start otherwise) but no token
    is ever verified — a seeded principal exercises the permission path.
    """

    def _build(
        self, tmp_path, *, processor: _FakeProcessor | None = None
    ) -> tuple[FastMCP, SubstrateStore, dict[str, HealthFeedState]]:
        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        feeds = {
            name: HealthFeedState() for name in ("settings", "context", "progress")
        }
        mcp = build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            store=store,
            processor=processor or _FakeProcessor(),
            health_feeds=feeds,
            seed_builtin_catalog=False,
        )
        return mcp, store, feeds

    async def _tool(self, mcp: FastMCP, name: str) -> Any:
        tools = await mcp.list_tools()
        matches = [t for t in tools if t.name == name]
        if not matches:
            raise AssertionError(f"tool {name!r} not registered")
        return matches[0].fn

    async def _with_principal(self, coro):
        """Run ``coro`` with a seeded READ+WRITE principal; reset after."""
        token = _seed_readwrite_principal()
        try:
            return await coro
        finally:
            _principal_var.reset(token)

    # ----- T7: read_settings -----

    async def test_all_six_tools_registered(self, tmp_path) -> None:
        mcp, _, _ = self._build(tmp_path)
        names = {t.name for t in await mcp.list_tools()}
        assert {
            "oneiric_read_settings",
            "oneiric_write_settings",
            "oneiric_read_context",
            "oneiric_write_context",
            "oneiric_read_progress",
            "oneiric_write_progress",
        } <= names

    async def test_read_settings_empty(self, tmp_path) -> None:
        mcp, _, _ = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_read_settings")
        result = await self._with_principal(fn())
        assert result["current"] is None
        assert result["history"] == []
        assert result["history_total"] == 0
        assert result["version"] is None

    async def test_read_settings_returns_current_and_history(self, tmp_path) -> None:
        mcp, store, _ = self._build(tmp_path)
        store.write_settings(
            SimpleNamespace(model_dump=lambda: {"version": "v1", "source": None})
        )
        fn = await self._tool(mcp, "oneiric_read_settings")
        result = await self._with_principal(fn())
        assert result["current"]["payload"]["version"] == "v1"
        assert len(result["history"]) == 1

    # ----- T8: write_settings -----

    async def test_write_settings_appends_and_records(self, tmp_path) -> None:
        mcp, store, feeds = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_write_settings")
        result = await self._with_principal(fn(version="v1", source="test"))
        assert isinstance(result["record_id"], str) and result["record_id"]
        assert result["version"] == "v1"
        bucket = store.read_settings()
        assert len(bucket["history"]) == 1
        assert bucket["current"]["payload"]["version"] == "v1"
        assert feeds["settings"].cycles_total == 1
        assert feeds["settings"].entities_count == 1

    async def test_write_settings_rejects_oversize_metadata(self, tmp_path) -> None:
        mcp, _, _ = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_write_settings")
        with pytest.raises(ValidationError):
            await self._with_principal(fn(version="v1", metadata={"k": "x" * 1025}))

    # ----- T9: read_context -----

    async def test_read_context_lists_tenants(self, tmp_path) -> None:
        mcp, store, _ = self._build(tmp_path)
        store.write_context(
            "acme",
            SimpleNamespace(
                model_dump=lambda: {
                    "tenant_id": "acme",
                    "version": "v1",
                    "kind": None,
                }
            ),
        )
        store.write_context(
            "contoso",
            SimpleNamespace(
                model_dump=lambda: {
                    "tenant_id": "contoso",
                    "version": "v1",
                    "kind": None,
                }
            ),
        )
        fn = await self._tool(mcp, "oneiric_read_context")
        result = await self._with_principal(fn())
        assert result["tenant_total"] == 2
        tenant_ids = {t["tenant_id"] for t in result["tenants"]}
        assert tenant_ids == {"acme", "contoso"}

    async def test_read_context_empty(self, tmp_path) -> None:
        mcp, _, _ = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_read_context")
        result = await self._with_principal(fn())
        assert result["tenant_total"] == 0
        assert result["tenants"] == []

    # ----- T10: write_context -----

    async def test_write_context_appends_to_tenant(self, tmp_path) -> None:
        mcp, store, feeds = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_write_context")
        await self._with_principal(fn(tenant_id="acme", version="v1"))
        await self._with_principal(fn(tenant_id="acme", version="v2", kind="blueprint"))
        bucket = store.read_context()
        tenant = bucket["tenants"]["acme"]
        assert len(tenant["history"]) == 2
        assert tenant["current"]["payload"]["version"] == "v2"
        assert feeds["context"].cycles_total == 2

    # ----- T11: read_progress -----

    async def test_read_progress_lists_workflows(self, tmp_path) -> None:
        mcp, store, _ = self._build(tmp_path)
        store.write_progress(
            SimpleNamespace(
                model_dump=lambda: {
                    "workflow_id": "wf-1",
                    "stage": "start",
                    "percent": 0,
                }
            )
        )
        store.write_progress(
            SimpleNamespace(
                model_dump=lambda: {
                    "workflow_id": "wf-2",
                    "stage": "start",
                    "percent": 0,
                }
            )
        )
        store.write_progress(
            SimpleNamespace(
                model_dump=lambda: {
                    "workflow_id": "wf-1",
                    "stage": "middle",
                    "percent": 50,
                }
            )
        )
        fn = await self._tool(mcp, "oneiric_read_progress")
        result = await self._with_principal(fn())
        assert result["workflow_total"] == 2
        wf_ids = {wf["workflow_id"] for wf in result["workflows"]}
        assert wf_ids == {"wf-1", "wf-2"}

    # ----- T12: write_progress -----

    async def test_write_progress_appends_snapshots(self, tmp_path) -> None:
        mcp, store, feeds = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_write_progress")
        r1 = await self._with_principal(
            fn(workflow_id="wf-1", stage="start", percent=10)
        )
        r2 = await self._with_principal(
            fn(workflow_id="wf-1", stage="middle", percent=50, note="halfway")
        )
        assert isinstance(r1["record_id"], str) and r1["record_id"]
        assert r2["percent"] == 50
        bucket = store.read_progress()
        wf = bucket["workflows"]["wf-1"]
        assert len(wf["snapshots"]) == 2
        assert feeds["progress"].cycles_total == 2

    async def test_write_progress_rejects_out_of_range_percent(self, tmp_path) -> None:
        mcp, _, _ = self._build(tmp_path)
        fn = await self._tool(mcp, "oneiric_write_progress")
        with pytest.raises(ValidationError):
            await self._with_principal(
                fn(workflow_id="wf-1", stage="start", percent=150)
            )


class TestSchedulerTool:
    """Tests for the ``schedule_task`` MCP tool (T13).

    ``schedule_task`` is ``allow_anonymous=True`` like every non-report
    tool, so a call without a Principal also runs. ``_with_principal``
    seeds a READ+WRITE principal to exercise the permission path the
    decorator enforces whenever a Principal IS presented.
    """

    def _build_with_processor(
        self, tmp_path, *, processor: _FakeProcessor | None
    ) -> FastMCP:
        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        feeds = {
            name: HealthFeedState() for name in ("settings", "context", "progress")
        }
        return build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            store=store,
            processor=processor,
            health_feeds=feeds,
            seed_builtin_catalog=False,
        )

    async def _tool(self, mcp: FastMCP, name: str) -> Any:
        tools = await mcp.list_tools()
        matches = [t for t in tools if t.name == name]
        if not matches:
            raise AssertionError(f"tool {name!r} not registered")
        return matches[0].fn

    async def _with_principal(self, coro):
        token = _seed_readwrite_principal()
        try:
            return await coro
        finally:
            _principal_var.reset(token)

    async def test_schedule_task_invokes_processor(self, tmp_path) -> None:
        """schedule_task should hand the assembled payload to processor.process."""
        processor = _FakeProcessor()
        mcp = self._build_with_processor(tmp_path, processor=processor)
        fn = await self._tool(mcp, "oneiric_schedule_task")
        result = await self._with_principal(
            fn(workflow="my-workflow", context={"k": "v"})
        )
        assert result["run_id"] == "run-xyz"
        assert processor.calls[0]["workflow"] == "my-workflow"
        assert processor.calls[0]["context"] == {"k": "v"}

    def test_build_mcp_server_raises_when_processor_missing(self, tmp_path) -> None:
        """silent-failure-hunter #1: explicit None processor must raise at
        startup rather than silently registering a tool that would 404
        at first call."""
        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        feeds = {"settings": HealthFeedState()}
        with pytest.raises(RuntimeError, match="schedule_task requires a processor"):
            build_mcp_server(
                _StubConfig(),
                auth_config=auth_config,
                providers=providers,
                store=store,
                processor=None,
                health_feeds=feeds,
            )


class TestHealthRoute:
    """Tests for the public ``GET /health`` route (T14).

    The route is registered via ``@mcp.custom_route`` so it bypasses the
    MCP tool layer and is exempt from ``@require_auth`` — k8s/LB health
    probes can hit it without a bearer token.

    A ``_FakeProcessor`` is supplied because ``build_mcp_server`` raises
    when ``processor is None`` (T13 silent-failure-hunter guard); passing
    a processor lets the test isolate the missing-route failure mode.
    """

    async def test_health_returns_200_when_all_feeds_healthy(self, tmp_path) -> None:
        from starlette.testclient import TestClient

        from oneiric.mcp.server import _record_feed_success

        auth_config, providers = _load_auth(tmp_path)
        store = SubstrateStore(root=tmp_path)
        # mcp-common: a feed with ingester_running=True AND cycles_total >= 1
        # AND entities_count > 0 is HEALTHY. We use the production
        # ``_record_feed_success`` wrapper so the contract is exercised
        # exactly as the substrate tools do.
        feeds = {"settings": HealthFeedState(ingester_running=True)}
        _record_feed_success(feeds["settings"], entities_count=3)
        mcp = build_mcp_server(
            _StubConfig(),
            auth_config=auth_config,
            providers=providers,
            store=store,
            processor=_FakeProcessor(),
            health_feeds=feeds,
            seed_builtin_catalog=False,
        )
        # FastMCP exposes the underlying Starlette ASGI app via .http_app().
        # custom_route() decorators add routes to that app, bypassing the
        # MCP tool layer, so the /health route is reachable via plain HTTP.
        app = mcp.http_app()
        client = TestClient(app)
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        # mcp-common HealthSnapshot envelope (Phase 1.4): status + checks.
        assert body["status"] == "healthy"
        assert "settings" in body["checks"]
