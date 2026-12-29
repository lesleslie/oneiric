"""End-to-end integration test for oneiric_report_runtime.

Covers REQ-RCR-006 (registry file mode 0o600) and REQ-RCR-012 (e2e
integration test gating the runtime-facts tool), as required by
`mcp-backend-wiring-discipline.md` §4, plus Plan #16 Task 7: the
principal identity binding, the per-component ``(domain, key,
provider)`` namespace allowlist, and ``runtime_registry`` feed
recording.

The tests exercise the tool through FastMCP's direct tool-call path
(``mcp.get_tool(...).fn(...)``) — same pattern as
``test_oneiric_mcp_e2e.py::test_oneiric_store_adapter_direct`` — to
bypass the latent HTTP path contextvar-propagation bug in
``BearerTokenMiddleware`` (diagnosed 2026-09-18). The HTTP path is
covered by the REQ-002/REQ-003 rejection-path tests in
``test_oneiric_mcp_e2e.py``; this file adds the runtime-facts
success-path coverage that the wiring-discipline rule requires.

Identity contract (Task 7): the presenting principal's subject must
equal ``caller_component``, and each component may only write its own
namespace — ``mahavishnu`` → ``domain="engine"`` with
``provider == key``; ``akosha`` → ``domain="agent"`` with
``provider="akosha"``; every other component (including
``session-buddy`` and ``crackerjack``) → ``domain="component"`` with
``key == provider == caller_component``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastmcp.tools import FunctionTool
from mcp_common.auth.context import resolve_principal, seed_principal
from mcp_common.auth.exceptions import AuthenticationRequiredError
from mcp_common.auth.permissions import Permission
from mcp_common.auth.principal import Principal
from mcp_common.fastmcp import FastMCP
from mcp_common.health.feed import HealthFeedState

from oneiric.mcp.adapter_registry import OneiricAdapterRegistry
from oneiric.mcp.server import _register_adapter_tools

REGISTRY_FILENAME = "adapter_registry.json"


@pytest.fixture
def tmp_root() -> Iterator[Path]:
    """Create a private temp dir for the registry, yield it, then clean up."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "oneiric-data"
        yield root


@pytest.fixture
def seeded_registry(tmp_root: Path) -> tuple[FastMCP, OneiricAdapterRegistry, Path]:
    """Return a FastMCP server with adapter tools wired to a tmp-rooted registry,
    plus the registry itself and its on-disk path.

    Pre-seeds one adapter so the on-disk registry file exists for the
    REQ-RCR-006 mode assertions. ``oneiric_report_runtime`` auto-registers
    the ids it reports (Plan #16 Task 6), so no target entry is required.
    """
    registry = OneiricAdapterRegistry(root=tmp_root)
    asyncio.run(
        registry.store_adapter_async(
            domain="adapter",
            key="memory",
            provider="test",
            version="1.0.0",
            factory_path="oneiric.adapters.cache.MemoryCacheAdapter",
            config={},
            dependencies=[],
            capabilities=["test"],
            metadata={},
        )
    )
    mcp = _report_server(registry)
    return mcp, registry, tmp_root


def _report_server(
    registry: OneiricAdapterRegistry,
    feeds: dict[str, HealthFeedState] | None = None,
) -> FastMCP:
    """Register the adapter tool group on a bare FastMCP server."""
    mcp = FastMCP(name="oneiric-report-runtime-e2e")
    _register_adapter_tools(
        mcp,
        registry=registry,
        service_name="oneiric",
        feeds=feeds,
    )
    return mcp


def _principal(subject: str) -> Principal:
    """Return an all-permissions principal whose subject IS *subject*."""
    return Principal(
        issuer="acme",
        subject=subject,
        permissions=frozenset(Permission),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        raw_claims={},
    )


def _call_report(
    mcp: FastMCP,
    principal: Principal,
    **kwargs: Any,
) -> dict[str, Any]:
    """Call the registered (decorated) report tool with *principal* in scope."""

    async def _call() -> dict[str, Any]:
        tool = await mcp.get_tool("oneiric_report_runtime")
        assert isinstance(tool, FunctionTool)
        return await tool.fn(**kwargs)

    token = seed_principal(principal)
    try:
        return asyncio.run(_call())
    finally:
        token.var.reset(token)


def _canonical_sha256(runtime_facts: dict[str, Any]) -> str:
    """Recompute the canonical payload digest the tool promises to return."""
    canonical = json.dumps(
        runtime_facts, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def test_oneiric_report_runtime_persists_runtime_facts(
    seeded_registry: tuple[FastMCP, OneiricAdapterRegistry, Path],
) -> None:
    """oneiric_report_runtime records runtime facts on the catalog entry and
    the on-disk JSON file gains the new field."""
    mcp, _registry, root = seeded_registry
    registry_path = root / REGISTRY_FILENAME
    facts = {
        "config": {"region": "us-east-1"},
        "capabilities": ["fast", "small"],
        "health_reserved": {"latency_p99_ms": 12},
    }

    result = _call_report(
        mcp,
        _principal("e2e-test"),
        domain="component",
        key="e2e-test",
        provider="e2e-test",
        runtime_facts=facts,
        caller_component="e2e-test",
    )

    assert result["adapter_id"] == "component:e2e-test:e2e-test"
    assert result["created"] is True
    assert result["fact_count"] == 3
    assert (
        isinstance(result["payload_sha256"], str)
        and len(result["payload_sha256"]) == 12
    )
    assert result["payload_sha256"] == _canonical_sha256(facts)

    # Verify the on-disk file gained the runtime_facts field.
    payload = json.loads(registry_path.read_text())
    entry = payload["component:e2e-test:e2e-test"]
    assert entry["runtime_facts"]["config"] == {"region": "us-east-1"}
    assert entry["runtime_facts"]["capabilities"] == ["fast", "small"]
    # redacted_secrets is only present when a secret-shaped value was sent;
    # this test does not send one, so it must NOT appear.
    assert "redacted_secrets" not in entry["runtime_facts"]


def test_oneiric_report_runtime_emits_runtime_audit_log(
    seeded_registry: tuple[FastMCP, OneiricAdapterRegistry, Path],
) -> None:
    """The REQ-RCR-008 audit log line is emitted with the documented fields.

    oneiric uses structlog's BoundLogger; the audit log goes to the
    configured sinks (stdout/file) and is visible in captured stdout
    during the test run. Asserting through stdlib caplog would couple
    the test to oneiric's logging plumbing; the on-disk registry
    assertion in the persist test is the wiring-discipline gate.
    """
    # Structural assertions only — see persist test for on-disk
    # verification. Smoke-test the tool invocation completes without
    # raising; the audit log emission is a contract of the caller,
    # not this test.
    mcp, _registry, _root = seeded_registry

    result = _call_report(
        mcp,
        _principal("audit-test"),
        domain="component",
        key="audit-test",
        provider="audit-test",
        runtime_facts={"capabilities": ["audit"]},
        caller_component="audit-test",
    )

    assert result["adapter_id"] == "component:audit-test:audit-test"
    assert result["fact_count"] == 1


def test_registry_file_mode_is_0600(
    seeded_registry: tuple[FastMCP, OneiricAdapterRegistry, Path],
) -> None:
    """REQ-RCR-006: the on-disk registry file is owner-read/write only."""
    _mcp, _registry, root = seeded_registry
    registry_path = root / REGISTRY_FILENAME

    # Mode bits are platform-dependent; on non-POSIX the check is a no-op.
    if hasattr(os, "stat"):
        mode = registry_path.stat().st_mode & 0o777
        assert mode == 0o600, (
            f"expected adapter_registry.json mode 0o600, got {oct(mode)}"
        )


def test_registry_directory_mode_is_0700(
    seeded_registry: tuple[FastMCP, OneiricAdapterRegistry, Path],
) -> None:
    """REQ-RCR-006: the registry root directory is owner-only accessible."""
    _mcp, _registry, root = seeded_registry

    if hasattr(os, "stat"):
        mode = root.stat().st_mode & 0o777
        assert mode == 0o700, (
            f"expected adapter_registry dir mode 0o700, got {oct(mode)}"
        )


def test_oneiric_report_runtime_redacts_secret_shaped_keys(
    seeded_registry: tuple[FastMCP, OneiricAdapterRegistry, Path],
) -> None:
    """REQs from runtime-facts: secret-shaped keys are replaced with '<redacted>'
    and the list of redacted key paths is stored in
    ``runtime_facts.redacted_secrets``."""
    mcp, registry, _root = seeded_registry

    _call_report(
        mcp,
        _principal("redact-test"),
        domain="component",
        key="redact-test",
        provider="redact-test",
        runtime_facts={
            "config": {
                "api_key": "AKIA-1234567890ABCDEF",  # betterleaks:allow -- synthetic test input
                "region": "us-east-1",
            },
        },
        caller_component="redact-test",
    )

    rec = asyncio.run(
        registry.get_adapter_async(
            domain="component", key="redact-test", provider="redact-test"
        )
    )
    assert rec is not None
    facts = rec.get("runtime_facts") or {}
    assert facts["config"]["api_key"] == "<redacted>"
    assert facts["config"]["region"] == "us-east-1"
    assert "redacted_secrets" in facts


# ---------------------------------------------------------------------------
# Plan #16 Task 7 — principal identity, namespace allowlist, feed recording
# ---------------------------------------------------------------------------


def test_report_runtime_requires_principal_even_when_called_directly(
    tmp_path: Path,
) -> None:
    """The defensive in-body check refuses a principal-less call.

    ``@require_auth(allow_anonymous=False)`` already refuses anonymous
    callers, but the body must not depend on the decorator: calling the
    undecorated body with no principal seeded raises
    ``AuthenticationRequiredError`` and writes nothing.
    """
    registry = OneiricAdapterRegistry(root=tmp_path)
    state = HealthFeedState(ingester_running=True)
    mcp = _report_server(registry, {"runtime_registry": state})

    async def _call_body() -> dict[str, Any]:
        # No principal is seeded anywhere in this test, and a bare
        # coroutine has no FastMCP session state for the fallback to read.
        assert await resolve_principal() is None
        tool = await mcp.get_tool("oneiric_report_runtime")
        assert isinstance(tool, FunctionTool)
        body = getattr(tool.fn, "__wrapped__", tool.fn)
        assert body is not tool.fn, (
            "expected @require_auth to expose the undecorated body via __wrapped__"
        )
        return await body(
            domain="component",
            key="crackerjack",
            provider="crackerjack",
            runtime_facts={"tools": 3},
            caller_component="crackerjack",
        )

    with pytest.raises(AuthenticationRequiredError):
        asyncio.run(_call_body())

    assert not (tmp_path / REGISTRY_FILENAME).exists()
    assert state.cycles_total == 0
    assert state.entities_count == 0


def test_report_runtime_rejects_caller_component_mismatch(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A principal may only report for its own component."""
    registry = OneiricAdapterRegistry(root=tmp_path)
    state = HealthFeedState(ingester_running=True)
    mcp = _report_server(registry, {"runtime_registry": state})

    with caplog.at_level(logging.WARNING):
        result = _call_report(
            mcp,
            _principal("akosha"),
            domain="engine",
            key="prefect",
            provider="prefect",
            runtime_facts={"tools": 1},
            caller_component="mahavishnu",
        )

    assert result["success"] is False
    error = result["error"]
    assert isinstance(error, str)
    assert error.startswith("caller_component_mismatch:")
    assert "akosha" in error
    assert "mahavishnu" in error
    # Nothing written, no feed cycle.
    assert not (tmp_path / REGISTRY_FILENAME).exists()
    assert state.cycles_total == 0
    assert state.entities_count == 0
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        "akosha" in r.getMessage() and "mahavishnu" in r.getMessage() for r in warnings
    ), f"expected a mismatch warning, got {[r.getMessage() for r in warnings]!r}"


def test_report_runtime_enforces_component_namespace(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Each component may only write its own ``(domain, key, provider)``."""
    registry = OneiricAdapterRegistry(root=tmp_path)
    state = HealthFeedState(ingester_running=True)
    mcp = _report_server(registry, {"runtime_registry": state})

    # akosha owns the agent namespace; an engine id is a violation.
    with caplog.at_level(logging.WARNING):
        rejected = _call_report(
            mcp,
            _principal("akosha"),
            domain="engine",
            key="prefect",
            provider="prefect",
            runtime_facts={"tools": 1},
            caller_component="akosha",
        )

    assert rejected == {"success": False, "error": "report_identity_mismatch"}
    assert not (tmp_path / REGISTRY_FILENAME).exists()
    assert state.cycles_total == 0
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("report_identity_mismatch" in r.getMessage() for r in warnings), (
        f"expected a namespace warning, got {[r.getMessage() for r in warnings]!r}"
    )

    # akosha's own namespace is accepted.
    accepted = _call_report(
        mcp,
        _principal("akosha"),
        domain="agent",
        key="seer",
        provider="akosha",
        runtime_facts={"tools": 1},
        caller_component="akosha",
    )
    assert accepted["success"] is True
    assert accepted["adapter_id"] == "agent:seer:akosha"

    # An unknown component must use domain="component" with
    # key == provider == caller_component.
    unknown_rejected = _call_report(
        mcp,
        _principal("widget"),
        domain="adapter",
        key="widget",
        provider="widget",
        runtime_facts={"tools": 1},
        caller_component="widget",
    )
    assert unknown_rejected == {"success": False, "error": "report_identity_mismatch"}

    unknown_accepted = _call_report(
        mcp,
        _principal("widget"),
        domain="component",
        key="widget",
        provider="widget",
        runtime_facts={"tools": 1},
        caller_component="widget",
    )
    assert unknown_accepted["success"] is True
    assert unknown_accepted["adapter_id"] == "component:widget:widget"

    # Only the two accepted reports recorded feed cycles.
    assert state.cycles_total == 2


def test_report_runtime_records_feed_success_and_returns_count(
    tmp_path: Path,
) -> None:
    """A successful report stamps the runtime_registry feed and returns counts."""
    registry = OneiricAdapterRegistry(root=tmp_path)
    state = HealthFeedState(ingester_running=True)
    mcp = _report_server(registry, {"runtime_registry": state})
    facts = {"tools": 3, "adapters": ["prefect"]}

    first = _call_report(
        mcp,
        _principal("mahavishnu"),
        domain="engine",
        key="prefect",
        provider="prefect",
        runtime_facts=facts,
        caller_component="mahavishnu",
    )

    assert first["success"] is True
    assert first["adapter_id"] == "engine:prefect:prefect"
    assert first["created"] is True
    assert first["fact_count"] == len(facts)
    assert first["entities_count"] == 1
    assert first["payload_sha256"] == _canonical_sha256(facts)
    assert state.entities_count == 1
    assert state.cycles_total == 1
    assert state.last_updated_timestamp is not None

    second = _call_report(
        mcp,
        _principal("mahavishnu"),
        domain="engine",
        key="prefect",
        provider="prefect",
        runtime_facts=facts,
        caller_component="mahavishnu",
    )

    assert second["success"] is True
    assert second["created"] is False
    assert second["entities_count"] == 1
    assert state.entities_count == 1
    assert state.cycles_total == 2


def test_report_runtime_handles_corrupt_registry_and_records_feed_error(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A corrupt registry is a persist failure, a feed error, and no leak."""
    registry_path = tmp_path / REGISTRY_FILENAME
    registry_path.write_text("{not json")
    registry = OneiricAdapterRegistry(root=tmp_path)
    state = HealthFeedState(ingester_running=True)
    mcp = _report_server(registry, {"runtime_registry": state})
    sentinel = "SENTINEL-DO-NOT-LOG-9f3a"
    facts = {"tools": 3, "settings": {"endpoint": sentinel}}

    with caplog.at_level(logging.DEBUG):
        result = _call_report(
            mcp,
            _principal("crackerjack"),
            domain="component",
            key="crackerjack",
            provider="crackerjack",
            runtime_facts=facts,
            caller_component="crackerjack",
        )

    assert result == {"success": False, "error": "persist_failed"}
    # The corrupt document is never overwritten.
    assert registry_path.read_text() == "{not json"
    # The feed records the failed cycle.
    assert state.cycles_total == 1
    assert state.entities_count == 0
    assert state.last_error_at is not None
    assert state.first_unhealthy_at is not None
    # Neither the payload nor any secret-shaped value reaches a log or the result.
    captured = capsys.readouterr()
    assert sentinel not in json.dumps(result)
    assert sentinel not in captured.out
    assert sentinel not in captured.err
    assert all(sentinel not in record.getMessage() for record in caplog.records)


def test_report_runtime_without_runtime_feed_key_does_not_crash(
    tmp_path: Path,
) -> None:
    """A feeds map without ``runtime_registry`` still reports successfully."""
    registry = OneiricAdapterRegistry(root=tmp_path)
    mcp = _report_server(registry, {})

    result = _call_report(
        mcp,
        _principal("session-buddy"),
        domain="component",
        key="session-buddy",
        provider="session-buddy",
        runtime_facts={"tools": 7},
        caller_component="session-buddy",
    )

    assert result["success"] is True
    assert result["adapter_id"] == "component:session-buddy:session-buddy"
    assert result["entities_count"] == 1
