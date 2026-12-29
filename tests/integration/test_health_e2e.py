"""End-to-end test for the oneiric MCP health-check enrichment (Phase 1.4).

Per ``docs/plans/2026-10-09-mcp-health-check-enrichment.md`` Phase 1.4
REQ-HC-001/002/003:

* ``GET /health`` returns 200 when the mcp-common aggregator reports
  ``HEALTHY`` or ``WARMING_UP``; 503 when it reports ``DEGRADED`` or
  ``FAILED`` (was the silent-200-degraded bug).
* The body is the canonical mcp-common ``HealthSnapshot`` envelope
  (``status`` + ``checks`` + ``reason_codes``).
* The ``oneiric_get_health`` MCP tool returns the same envelope shape.
* ``HEALTH_FEED_HALFLIFE_SECONDS=60`` is the per-repo default; the
  pre-60s decay window is the soft-rollout safeguard against fresh
  server 503-flicker.

Plan #16 Task 8 adds the caller-driven feed contract: ``settings`` /
``context`` / ``progress`` have no producer process, so a feed that was
never written is reported ``idle`` — excluded from the aggregate status
and from the typed snapshot handed to the metrics helper — instead of
being pre-warmed with a fabricated success cycle.
"""

from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_common.auth.context import seed_principal
from mcp_common.auth.permissions import Permission
from mcp_common.auth.principal import Principal
from mcp_common.fastmcp import FastMCP
from mcp_common.health.feed import HealthFeedState
from starlette.testclient import TestClient

from oneiric.mcp import server
from oneiric.mcp.adapter_registry import OneiricAdapterRegistry
from oneiric.mcp.config import (
    OneiricMCPAuthConfig,
    build_provider_factories,
    load_auth_config,
)
from oneiric.mcp.server import (
    _aggregate_health_status,
    _record_feed_error,
    _record_feed_success,
    _register_adapter_tools,
    _resolve_feeds,
    _resolve_health_halflife,
    build_mcp_server,
)


class _StubProcessor:
    """Minimal scheduler processor — ``build_mcp_server`` requires one."""

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]:
        return {"run_id": "run-e2e", "results": {"ok": True}}


def _build_mcp(*, feeds: dict[str, HealthFeedState]) -> FastMCP:
    """Build a real FastMCP server wired to the test-supplied feeds.

    Pass ``feeds`` explicitly so each test owns its lifecycle. Auth is
    enabled — ``build_mcp_server`` refuses to start without it — with a
    local-token provider whose registry file does not exist. No token is
    verified here and ``oneiric_get_health`` is ``allow_anonymous=True``,
    so the tool surface is reachable without seeding a Principal.
    """
    auth_config, providers = load_auth_config(
        OneiricMCPAuthConfig(
            enabled=True,
            service_name="oneiric",
            default_provider="local_token",
            trusted_issuers=["oneiric-local"],
            providers={
                "local_token": {
                    "type": "local_token",
                    "tokens_file": str(
                        Path(tempfile.gettempdir()) / "oneiric-health-e2e-tokens.json"
                    ),
                }
            },
        ),
        provider_factories=build_provider_factories(),
    )
    return build_mcp_server(
        SimpleNamespace(name="oneiric-health-e2e"),
        auth_config=auth_config,
        providers=providers,
        processor=_StubProcessor(),
        health_feeds=feeds,
        seed_builtin_catalog=False,
    )


def _http_app(mcp: FastMCP):
    return mcp.http_app()


def _healthy_signer_state() -> SimpleNamespace:
    """Return a stub SignerFeedState the /health projection reads HEALTHY.

    ``_aggregate_health_status`` only reads ``manifest.as_dict()``,
    ``last_updated_timestamp``, ``cycles_total`` and ``errors_total`` off
    the lifespan-owned singleton, so a stub keeps the aggregate
    deterministic without touching the operator's signer keypair.
    """
    return SimpleNamespace(
        manifest=SimpleNamespace(as_dict=lambda: {"key_count": 2, "pubkeys": []}),
        last_updated_timestamp=time.time(),
        cycles_total=1,
        errors_total=0,
    )


def _report_server(
    registry: OneiricAdapterRegistry,
    feeds: dict[str, HealthFeedState],
) -> FastMCP:
    """Register the adapter tool group (incl. report_runtime) on a bare server."""
    mcp = FastMCP(name="oneiric-health-e2e-report")
    _register_adapter_tools(
        mcp,
        registry=registry,
        service_name="oneiric",
        feeds=feeds,
    )
    return mcp


def _call_report(mcp: FastMCP, subject: str, **kwargs: Any) -> dict[str, Any]:
    """Call the report tool with a seeded principal whose subject is *subject*."""
    principal = Principal(
        issuer="acme",
        subject=subject,
        permissions=frozenset(Permission),
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        raw_claims={},
    )

    async def _call() -> dict[str, Any]:
        tool = await mcp.get_tool("oneiric_report_runtime")
        return await tool.fn(**kwargs)

    token = seed_principal(principal)
    try:
        return asyncio.run(_call())
    finally:
        token.var.reset(token)


class TestHealthHalflifeDefault:
    """``HEALTH_FEED_HALFLIFE_SECONDS=60`` per Phase 1.4 REQ-HC-002."""

    def test_default_halflife_is_60(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("HEALTH_FEED_HALFLIFE_SECONDS", raising=False)
        assert _resolve_health_halflife() == 60.0

    def test_env_override_honored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("HEALTH_FEED_HALFLIFE_SECONDS", "300")
        assert _resolve_health_halflife() == 300.0

    def test_garbage_env_falls_back_to_60(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("HEALTH_FEED_HALFLIFE_SECONDS", "not-a-number")
        assert _resolve_health_halflife() == 60.0


class TestHealthRouteReturns503OnDegraded:
    """Phase 1.4 REQ-HC-002: /health flips to 503 when any feed is broken.

    Pre-migration the route returned 200 with a degraded envelope; the
    silent-degraded case was the Phase 1 trigger. Post-migration the
    route uses mcp-common's aggregator and returns the correct HTTP
    code per the StatusValue -> http_code mapping.
    """

    def test_200_when_all_feeds_healthy(self) -> None:
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        for check in body["checks"].values():
            assert check["status"] == "healthy"
            assert check["healthy"] is True

    def test_200_when_runtime_registry_is_warming_up(self) -> None:
        """Per plan: WARMING_UP returns 200 (warm-but-slow = serving).

        Only ``runtime_registry`` has a producer, so it is the only feed
        that can warm up: cycled once, still empty. The caller-driven
        feeds are never written here and report ``idle`` (Plan #16
        Task 8) instead of dragging the aggregate to FAILED.
        """
        feeds = _resolve_feeds(None)
        # One cycle with entities_count=0 -> WARMING_UP_EMPTY_FEED.
        _record_feed_success(feeds["runtime_registry"], entities_count=0)
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "warming_up"
        assert body["checks"]["runtime_registry"]["status"] == "warming_up"
        for name in ("settings", "context", "progress"):
            assert body["checks"][name]["status"] == "idle"

    def test_503_when_any_feed_has_recent_error(self) -> None:
        """The Phase 1 silent-200-degraded bug: must be 503 now."""
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        # settings becomes degraded via record_error (last_error_at=now).
        _record_feed_error(feeds["settings"])
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["checks"]["settings"]["status"] == "degraded"
        assert "error_within_halflife" in body["checks"]["settings"]["reason_codes"]

    def test_503_when_feed_never_populated(self) -> None:
        """HNSW hardening: ingester claims to be running but never cycled.

        Since Plan #16 Task 8 removed the ``launch_mcp`` pre-warm this is
        the truthful fresh-server state: ``runtime_registry`` is DEGRADED
        (503) until the first ``oneiric_report_runtime`` call, while the
        never-written caller-driven feeds are reported ``idle`` and stay
        out of the aggregate.
        """
        # runtime_registry defaults to ingester_running=True with
        # cycles_total=0 -> FEED_NEVER_POPULATED -> DEGRADED -> 503.
        feeds = _resolve_feeds(None)
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["checks"]["runtime_registry"]["status"] == "degraded"
        assert (
            "feed_never_populated" in body["checks"]["runtime_registry"]["reason_codes"]
        )
        for name in ("settings", "context", "progress"):
            assert body["checks"][name]["status"] == "idle"

    def test_503_when_ingester_not_running(self) -> None:
        """Producer dead + empty feed = FAILED -> 503.

        The caller-driven feeds in this caller-supplied map were never
        written, so they are ``idle`` (Plan #16 Task 8) and the FAILED
        verdict comes from ``runtime_registry`` alone.
        """
        feeds = {
            "settings": HealthFeedState(ingester_running=False),
            "context": HealthFeedState(ingester_running=False),
            "progress": HealthFeedState(ingester_running=False),
            "runtime_registry": HealthFeedState(ingester_running=False),
        }
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "failed"
        assert (
            "ingester_not_running" in body["checks"]["runtime_registry"]["reason_codes"]
        )
        assert body["checks"]["settings"]["status"] == "idle"


class TestHealthSnapshotShape:
    """The body must be the canonical mcp-common ``HealthSnapshot``.

    The shape is::

        {
            "status": "healthy" | "warming_up" | "degraded" | "failed",
            "checks": {
                feed_name: {"status": ..., "healthy": bool, "reason_codes": [str, ...]}
            },
            "reason_codes": [str, ...],  # worst feed's codes
        }

    All four substrate feeds (settings/context/progress/runtime_registry)
    must appear in ``checks`` so operators can localize failures.
    """

    def test_envelope_has_required_keys(self) -> None:
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        _status_code, snapshot = _aggregate_health_status(feeds)
        assert set(snapshot.keys()) == {"status", "checks", "reason_codes"}
        # The four substrate feeds must all appear so an operator can
        # localize a failure. This is a SUBSET requirement, not an exact
        # set: the skills_signer feed is projected in at probe time from
        # lifespan-owned state (Phase 1.5), so it is present once the
        # server lifespan has run and absent before that.
        assert {
            "settings",
            "context",
            "progress",
            "runtime_registry",
        } <= set(snapshot["checks"].keys())
        for name in ("settings", "context", "progress", "runtime_registry"):
            check = snapshot["checks"][name]
            # Core verdict plus the four mandatory feed fields from the
            # MCP backend wiring discipline (REQ-HC-001/002/003). Every
            # feed carries them; the Phase 1.4 enrichment added them.
            assert set(check.keys()) == {
                "status",
                "healthy",
                "reason_codes",
                "entities_count",
                "last_updated_timestamp",
                "errors_total",
                "cycles_total",
            }
        # The envelope contract holds for every feed, whatever else a
        # feed may add to its own check.
        for check in snapshot["checks"].values():
            assert {"status", "healthy", "reason_codes"} <= set(check.keys())

    def test_reason_codes_are_string_enum_values(self) -> None:
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        _status_code, snapshot = _aggregate_health_status(feeds)
        # JSON-encoded reason codes are plain strings (mcp-common uses
        # StrEnum); operators should not see ``ReasonCode.X`` literals.
        for codes in [
            snapshot["reason_codes"],
            *(c["reason_codes"] for c in snapshot["checks"].values()),
        ]:
            for code in codes:
                assert isinstance(code, str)


class TestOneiricGetHealthMcpTool:
    """The ``oneiric_get_health`` MCP tool (Phase 1.4 new tool)."""

    def test_tool_is_registered(self) -> None:
        mcp = _build_mcp(feeds=_resolve_feeds(None))
        tools = asyncio.run(mcp.list_tools())
        names = {t.name for t in tools}
        assert "oneiric_get_health" in names

    def test_tool_returns_snapshot_with_status_and_checks(self) -> None:
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=5)
        mcp = _build_mcp(feeds=feeds)
        tools = asyncio.run(mcp.list_tools())
        health_tool = next(t for t in tools if t.name == "oneiric_get_health")
        result = asyncio.run(health_tool.fn())
        assert result["status"] == "healthy"
        assert "settings" in result["checks"]
        assert "runtime_registry" in result["checks"]
        for check in result["checks"].values():
            assert check["status"] == "healthy"
            assert check["healthy"] is True

    def test_tool_reports_idle_bucket_feeds_for_fresh_server(self) -> None:
        """A freshly-booted oneiric: idle bucket feeds, degraded registry.

        Plan #16 Task 8 replaced the pre-warmed WARMING_UP baseline: the
        caller-driven feeds have never been written (idle, excluded from
        the aggregate) and ``runtime_registry`` has never seen a report
        (degraded / ``feed_never_populated``).
        """
        feeds = _resolve_feeds(None)
        mcp = _build_mcp(feeds=feeds)
        tools = asyncio.run(mcp.list_tools())
        health_tool = next(t for t in tools if t.name == "oneiric_get_health")
        result = asyncio.run(health_tool.fn())
        assert result["status"] == "degraded"
        for name in ("settings", "context", "progress"):
            check = result["checks"][name]
            assert check["status"] == "idle"
            assert check["healthy"] is False
            assert check["reason_codes"] == ["no_producer_caller_driven"]
        runtime = result["checks"]["runtime_registry"]
        assert runtime["status"] == "degraded"
        assert "feed_never_populated" in runtime["reason_codes"]


class TestHalflifeDecay:
    """An error older than the halflife decayed to HEALTHY.

    Per the mcp-common ``is_healthy`` contract: ``last_error_at`` within
    the halflife window -> DEGRADED; outside -> HEALTHY (decayed). The
    60s default is the soft-rollout safeguard.
    """

    def test_error_within_halflife_is_degraded(self) -> None:
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        _record_feed_error(feeds["settings"])
        status_code, snapshot = _aggregate_health_status(feeds)
        assert status_code == 503
        assert snapshot["status"] == "degraded"
        assert "error_within_halflife" in snapshot["checks"]["settings"]["reason_codes"]

    def test_error_outside_halflife_decays_to_healthy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Forge last_error_at far in the past and assert HEALTHY again."""
        import time

        monkeypatch.setenv("HEALTH_FEED_HALFLIFE_SECONDS", "60")
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        # settings had an error 10 minutes ago — well past the 60s halflife.
        feeds["settings"].last_error_at = time.time() - 600.0
        feeds["settings"].errors_total = 1
        status_code, snapshot = _aggregate_health_status(feeds)
        assert status_code == 200
        assert snapshot["status"] == "healthy"


class TestHealthMetrics:
    """Phase 1.4 observability: per-feed Prometheus metrics on every /health hit.

    The contract (per the mcp-common convention with ``repo="oneiric"``):

    * ``health_feed_status{repo, feed, status}`` — 1.0 for the current
      status per feed, 0.0 for the other three.
    * ``health_feed_errors_within_window{repo, feed}`` — counter of
      errors since the last success per feed.
    * ``mcp_common_health_halflife_seconds{repo}`` — current halflife.
    """

    def test_metrics_emitted_with_repo_label(self) -> None:
        from prometheus_client import generate_latest

        from oneiric.mcp.server import _health_metrics_registry

        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        # Hit the route to trigger metric emission.
        client.get("/health")
        metrics = generate_latest(_health_metrics_registry).decode()
        # Per-feed, all four substrate feeds must have a status=healthy
        # series with value 1.0 (after a successful cycle).
        for feed_name in ("settings", "context", "progress", "runtime_registry"):
            needle = (
                f'health_feed_status{{feed="{feed_name}",'
                f'repo="oneiric",status="healthy"}} 1.0'
            )
            assert needle in metrics, (
                f"missing metric for {feed_name}: looked for {needle!r}"
            )

    def test_halflife_metric_matches_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from prometheus_client import generate_latest

        from oneiric.mcp.server import _health_metrics_registry

        monkeypatch.setenv("HEALTH_FEED_HALFLIFE_SECONDS", "120")
        feeds = _resolve_feeds(None)
        for f in feeds.values():
            _record_feed_success(f, entities_count=3)
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        client.get("/health")
        metrics = generate_latest(_health_metrics_registry).decode()
        assert 'mcp_common_health_halflife_seconds{repo="oneiric"} 120.0' in metrics


class TestCallerDrivenFeedTruthfulness:
    """Plan #16 Task 8: caller-driven feeds report idle until written."""

    def test_bucket_feeds_report_idle_after_metrics_and_without_raising(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Idle entries are spliced AFTER the typed snapshot reaches metrics."""
        captured: dict[str, Any] = {}
        monkeypatch.setattr(
            server,
            "update_health_metrics",
            lambda **kw: captured.update(kw["snap"]),
        )
        code, body = server._aggregate_health_status(server._resolve_feeds())
        for name in ("settings", "context", "progress"):
            entry = body["checks"][name]
            assert entry["status"] == "idle"
            assert entry["reason_codes"] == ["no_producer_caller_driven"]
            assert entry["last_updated_timestamp"] is None
            assert entry["errors_total"] == 0
            assert entry["entities_count"] == 0
            assert entry["cycles_total"] == 0
            assert entry["healthy"] is False
            # The typed snapshot handed to the metrics helper has no
            # idle entry: mcp-common reads ``verdict["status"].value``.
            assert captured["checks"].get(name) is None
        assert isinstance(code, int)

    def test_resolve_feeds_none_uses_false_for_caller_driven_feeds(self) -> None:
        """The default map matches ``_build_warm_feeds`` in the launcher."""
        feeds = server._resolve_feeds(None)
        assert feeds["runtime_registry"].ingester_running is True
        assert all(
            feeds[name].ingester_running is False
            for name in ("settings", "context", "progress")
        )
        assert server.CALLER_DRIVEN_FEEDS == frozenset(
            {"settings", "context", "progress"}
        )

    def test_error_only_caller_driven_feed_participates_instead_of_idle(self) -> None:
        """An error bumps ``cycles_total``, so the feed is no longer idle."""
        feeds = server._resolve_feeds(None)
        server._record_feed_error(feeds["settings"])
        assert feeds["settings"].cycles_total == 1

        _code, body = server._aggregate_health_status(feeds)
        entry = body["checks"]["settings"]
        assert entry["status"] == "degraded"
        assert "error_within_halflife" in entry["reason_codes"]
        assert body["checks"]["context"]["status"] == "idle"

    def test_idle_caller_driven_feeds_do_not_degrade_overall_health_or_metrics(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A populated runtime_registry + healthy signer stays HEALTHY/200."""
        captured: dict[str, Any] = {}
        monkeypatch.setattr(
            server,
            "update_health_metrics",
            lambda **kw: captured.update(kw["snap"]),
        )
        monkeypatch.setattr(
            server, "_get_signer_state_for_health", _healthy_signer_state
        )
        feeds = server._resolve_feeds(None)
        server._record_feed_success(feeds["runtime_registry"], entities_count=4)

        code, body = server._aggregate_health_status(feeds)
        assert code == 200
        assert body["status"] == "healthy"
        assert body["checks"]["runtime_registry"]["status"] == "healthy"
        assert body["checks"]["skills_signer"]["status"] == "healthy"
        assert [
            body["checks"][name]["status"]
            for name in ("settings", "context", "progress")
        ] == ["idle", "idle", "idle"]
        # Metrics never see an idle status.
        assert "idle" not in {
            str(getattr(verdict["status"], "value", verdict["status"]))
            for verdict in captured["checks"].values()
        }

    def test_runtime_registry_feed_degraded_until_first_report_then_healthy(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The registry feed reflects reports since process start."""
        monkeypatch.setattr(server, "_get_signer_state_for_health", lambda: None)
        registry = OneiricAdapterRegistry(root=tmp_path)
        feeds = server._resolve_feeds(None)
        mcp = _report_server(registry, feeds)

        code, body = server._aggregate_health_status(feeds)
        assert code == 503
        entry = body["checks"]["runtime_registry"]
        assert entry["status"] == "degraded"
        assert "feed_never_populated" in entry["reason_codes"]

        result = _call_report(
            mcp,
            "mahavishnu",
            domain="engine",
            key="prefect",
            provider="prefect",
            runtime_facts={"version": "3.4.0"},
            caller_component="mahavishnu",
        )
        assert result["success"] is True

        code, body = server._aggregate_health_status(feeds)
        assert code == 200
        entry = body["checks"]["runtime_registry"]
        assert entry["status"] == "healthy"
        assert entry["entities_count"] > 0

    def test_no_strict_health_parser_breaks_on_idle(self) -> None:
        """No consumer rebuilds a typed enum from Oneiric's /health body.

        ``idle`` is an Oneiric-local status string, not a
        ``mcp_common.health.feed.StatusValue`` member, so a consumer that
        rebuilt the enum from the wire (``StatusValue(entry["status"])``,
        ``ReasonCode(...)``) or read ``entry["status"].value`` would raise
        on an idle feed. The Task 8 audit found no such parser; this test
        keeps it that way for Oneiric itself and — when the sibling repos
        are checked out under ``~/Projects`` — for the four downstream
        consumers, scanning only files that reference Oneiric's health
        surface.
        """
        strict = re.compile(r"StatusValue\(|ReasonCode\(|\[\"status\"\]\.value")
        oneiric_health = re.compile(r"8681|oneiric_get_health|oneiric.{0,40}/health")
        skip_dirs = {
            "tests",
            "test",
            "docs",
            "examples",
            "htmlcov",
            "build",
            "dist",
            "node_modules",
        }
        oneiric_root = Path(__file__).resolve().parents[2]
        roots = [oneiric_root]
        projects = Path.home() / "Projects"
        roots += [
            projects / name
            for name in ("mahavishnu", "akosha", "session-buddy", "crackerjack")
            if (projects / name).is_dir()
        ]
        offenders: list[str] = []
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                # Prune in place so the walk never descends into a venv,
                # a checkout's tests, or generated output.
                dirnames[:] = sorted(
                    name
                    for name in dirnames
                    if name not in skip_dirs and not name.startswith(".")
                )
                for filename in sorted(filenames):
                    if not filename.endswith(".py"):
                        continue
                    path = Path(dirpath) / filename
                    rel = path.relative_to(root)
                    try:
                        text = path.read_text(encoding="utf-8", errors="ignore")
                    except OSError:  # pragma: no cover - unreadable file
                        continue
                    if root != oneiric_root and not oneiric_health.search(text):
                        continue
                    for lineno, raw_line in enumerate(text.splitlines(), 1):
                        # Comments and prose about the pattern are not code.
                        line = raw_line.strip()
                        if line.startswith("#"):
                            continue
                        line = re.sub(r"\s#.*$", "", line)
                        if strict.search(line):
                            offenders.append(f"{root.name}/{rel}:{lineno}: {line}")
        assert offenders == [], (
            "strict /health parsers would raise on an idle feed:\n"
            + "\n".join(offenders)
        )


class TestToolAnnotationsHealthFeed:
    """Phase 4 REQ-FLEETMEM-004: the ``tool_annotations`` /health feed.

    The entry is built by
    ``mcp_common.health.tool_annotations.collect_tool_annotations_health``
    and reports ``annotated_count`` / ``total_count`` / ``missing_count``
    alongside the four feed fields. A tool served without the four
    ``ToolAnnotations`` hints degrades the entry; a measurement failure
    degrades it instead of breaking ``/health``.
    """

    @staticmethod
    def _healthy_feeds() -> dict[str, HealthFeedState]:
        feeds = _resolve_feeds(None)
        for feed in feeds.values():
            _record_feed_success(feed, entities_count=3)
        return feeds

    def test_all_tools_annotated_reports_healthy_entry(self) -> None:
        feeds = self._healthy_feeds()
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 200
        entry = resp.json()["checks"]["tool_annotations"]
        assert entry["status"] == "healthy"
        assert entry["healthy"] is True
        assert entry["total_count"] > 0
        assert entry["annotated_count"] == entry["total_count"]
        assert entry["missing_count"] == 0
        assert entry["entities_count"] == entry["annotated_count"]
        assert entry["cycles_total"] == 1
        assert entry["errors_total"] == 0
        assert entry["last_updated_timestamp"] is not None
        assert entry["source"] == (
            "mcp_common.health.tool_annotations.collect_tool_annotations_health"
        )

    def test_unannotated_tool_degrades_entry_and_bumps_counter(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import mcp_common.health.tool_annotations as tool_annotations_module
        from mcp_common.tools import annotations as annotations_module
        from prometheus_client import generate_latest

        from oneiric.mcp.server import _health_metrics_registry

        async def _fake_measure(_server: object) -> object:
            return annotations_module.AnnotationCoverage(annotated=2, total=3)

        monkeypatch.setattr(
            tool_annotations_module, "measure_tool_annotations", _fake_measure
        )
        feeds = self._healthy_feeds()
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        entry = body["checks"]["tool_annotations"]
        assert entry["status"] == "degraded"
        assert entry["healthy"] is False
        assert entry["missing_count"] > 0
        assert entry["missing_count"] == 1
        assert entry["annotated_count"] == 2
        assert entry["total_count"] == 3
        assert "error_within_halflife" in entry["reason_codes"]
        assert body["status"] == "degraded"
        assert "error_within_halflife" in body["reason_codes"]
        metrics = generate_latest(_health_metrics_registry).decode()
        needle = 'mcp_common_tool_annotation_missing_total{repo="oneiric"}'
        assert needle in metrics

    def test_measurement_failure_degrades_entry_without_breaking_health(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import mcp_common.health.tool_annotations as tool_annotations_module

        async def _boom(_server: object) -> dict[str, Any]:
            raise RuntimeError("tools/list failed")

        monkeypatch.setattr(
            tool_annotations_module, "collect_tool_annotations_health", _boom
        )
        feeds = self._healthy_feeds()
        client = TestClient(_http_app(_build_mcp(feeds=feeds)))
        resp = client.get("/health")
        assert resp.status_code == 503
        body = resp.json()
        entry = body["checks"]["tool_annotations"]
        assert entry["status"] == "degraded"
        assert entry["healthy"] is False
        assert entry["reason_codes"] == ["tool_listing_failed"]
        assert entry["errors_total"] == 1
        assert entry["annotated_count"] == 0
        assert entry["total_count"] == 0
        assert body["status"] == "degraded"

    def test_entry_agrees_on_http_health_and_get_health_tool(self) -> None:
        feeds = self._healthy_feeds()
        mcp = _build_mcp(feeds=feeds)
        client = TestClient(_http_app(mcp))
        resp = client.get("/health")

        async def _call_tool() -> dict[str, Any]:
            tool = await mcp.get_tool("oneiric_get_health")
            return await tool.fn()

        tool_body = asyncio.run(_call_tool())
        http_entry = resp.json()["checks"]["tool_annotations"]
        tool_entry = tool_body["checks"]["tool_annotations"]
        for field in (
            "status",
            "healthy",
            "annotated_count",
            "total_count",
            "missing_count",
            "entities_count",
            "errors_total",
        ):
            assert http_entry[field] == tool_entry[field]
