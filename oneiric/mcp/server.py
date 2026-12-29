"""Oneiric FastMCP server — substrate state + workflow task scheduling.

REQ-001 / REQ-002: single FastMCP server replaces the legacy aiohttp
SubstrateHTTPServer and SchedulerHTTPServer. Auth is delegated to
mcp-common's BearerTokenMiddleware; this module only declares the
tool surface and per-tool permissions. Auth is mandatory:
:func:`build_mcp_server` refuses to start when it is disabled or when no
provider is configured, and every ``@require_auth`` decorator states its
own literal ``allow_anonymous`` value — ``True`` for all tools except
``oneiric_report_runtime``, which is fail-closed.

Public entrypoint: build_mcp_server(config, *, auth_config, providers,
store=None, processor=None) -> mcp_common.fastmcp.FastMCP.

The CLI (``oneiric mcp``) wires the auth config + store + processor
into this entrypoint at startup.

Health aggregation
-----------------

Per the mcp-health-check-enrichment plan (Phase 1.4, REQ-HC-001/002/003),
this server's ``GET /health`` route and the ``oneiric_get_health`` MCP
tool both consume the canonical :func:`mcp_common.health.aggregator.
aggregate_feed_states` aggregator. The per-feed
:class:`mcp_common.health.feed.HealthFeedState` is mutated by the
substrate tools via the :func:`_record_feed_success` / :func:`_record_feed_error`
wrappers (the mcp-common recorders are pure state mutators — they do
not bump ``cycles_total``; that is the caller's responsibility per
the mcp-common contract).

Plan #16 Task 8 made the feeds truthful. Only the WRITE substrate tools
and ``oneiric_report_runtime`` record a cycle; the read tools record
nothing, so a read is neither a producer cycle nor a feed error. The
caller-driven feeds (:data:`CALLER_DRIVEN_FEEDS`) have no producer
process at all: one that was never written is excluded from the
aggregate and from the typed snapshot handed to the metrics helper, and
is spliced into the body afterwards as an Oneiric-local ``idle`` entry.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Protocol

from mcp_common.auth.config import AuthConfig
from mcp_common.auth.context import resolve_principal
from mcp_common.auth.decorator import require_auth
from mcp_common.auth.exceptions import AuthenticationRequiredError
from mcp_common.auth.middleware import BearerTokenMiddleware
from mcp_common.auth.permissions import Permission
from mcp_common.auth.provider import IdentityProvider
from mcp_common.fastmcp import FastMCP
from mcp_common.health.aggregator import (
    HealthSnapshot,
    StatusValue,
    aggregate_feed_states,
)
from mcp_common.health.feed import (
    HealthFeedState,
    record_error,
    record_success,
)
from mcp_common.health.metrics import update_health_metrics
from starlette.requests import Request
from starlette.responses import JSONResponse

from oneiric.core.logging import get_logger as _oneiric_get_logger

from .agents_tools import register_agents_tools as _register_agents_tools
from .signer_feed import (
    SignerFeedState as _SignerFeedState,
)
from .signer_feed import (
    get_signer_feed_state as _get_signer_feed_state,
)
from .signer_feed import (
    init_signer_feed_state as _init_signer_feed_state,
)

if TYPE_CHECKING:  # pragma: no cover - guarded import
    from oneiric.mcp.adapter_registry import OneiricAdapterRegistry
    from oneiric.mcp.store import SubstrateStore

# REQ-RCR-008: per-call audit log for every oneiric_report_runtime call.
# Structured log fields are picked up by Oneiric's JSON logger formatter.
_runtime_audit_logger = _oneiric_get_logger("oneiric.mcp.runtime_registry.audit")

# Plan #16 Task 7: identity rejections (caller_component mismatch, namespace
# violation) are security events, so they go through the stdlib logger —
# operator pipelines and pytest's caplog both see them, which the
# structlog-backed audit logger above does not guarantee in every
# deployment (structlog's default factory writes straight to stdout).
_report_identity_logger = logging.getLogger(__name__)

# The /health feed oneiric_report_runtime owns (see _resolve_feeds).
_RUNTIME_REGISTRY_FEED = "runtime_registry"

# Plan #16 Task 8: the substrate feeds whose only producer is a caller
# (an MCP client writing settings/context/progress). They have no
# ingester process, so they are built with ``ingester_running=False``
# and a feed that was never written is reported ``idle`` instead of
# being pre-warmed with a fabricated success cycle.
CALLER_DRIVEN_FEEDS: frozenset[str] = frozenset({"settings", "context", "progress"})

# The Oneiric-local reason code carried by an idle caller-driven feed.
# Deliberately NOT an mcp_common ``ReasonCode`` member: idle entries
# never reach the typed snapshot the metrics helper consumes, so they
# cannot widen that enum's wire contract.
_IDLE_REASON_CODE = "no_producer_caller_driven"

# Phase 4 of the fleet memory retrieval quality plan (REQ-FLEETMEM-004):
# the /health feed reporting ToolAnnotations coverage on the served
# tools/list, plus the dotted source string its entry names.
_TOOL_ANNOTATIONS_FEED = "tool_annotations"
_TOOL_ANNOTATIONS_SOURCE = (
    "mcp_common.health.tool_annotations.collect_tool_annotations_health"
)

# Severity ordering for the Oneiric-side roll-up of the entry built by
# mcp-common's single-feed helper. Mirrors
# ``mcp_common.health.feed.StatusValue`` (HEALTHY < WARMING_UP < DEGRADED
# < FAILED); an unknown status maps to DEGRADED so an unclassifiable feed
# cannot hide behind a healthy aggregate.
_STATUS_SEVERITY: dict[str, int] = {
    "healthy": 0,
    "warming_up": 1,
    "degraded": 2,
    "failed": 3,
}


def _canonical_payload_sha256(runtime_facts: dict[str, Any]) -> str:
    """Return the 12-hex canonical digest of a caller's ``runtime_facts``.

    The digest is taken over
    ``json.dumps(runtime_facts, sort_keys=True, separators=(",", ":"),
    ensure_ascii=False)``, so the same payload hashes identically whatever
    its key order or whitespace, and a caller can recompute it to
    correlate with the audit log entry.
    """
    canonical = json.dumps(
        runtime_facts, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def _report_namespace_allowed(
    *,
    caller_component: str,
    domain: str,
    key: str,
    provider: str,
) -> bool:
    """Return True when *caller_component* may write ``(domain, key, provider)``.

    Every component owns exactly one namespace:

    * ``mahavishnu`` — engine ids, where ``provider == key``.
    * ``akosha`` — agent ids under the ``akosha`` provider (any key).
    * every other component (``session-buddy``, ``crackerjack``, and any
      component Oneiric does not know) — the canonical component id:
      ``domain == "component"`` with ``key == provider == caller_component``.

    Anything else is an identity violation: an authenticated component
    must not be able to overwrite another component's runtime facts.
    """
    if caller_component == "mahavishnu":
        return domain == "engine" and provider == key
    if caller_component == "akosha":
        return domain == "agent" and provider == "akosha"
    return domain == "component" and key == provider == caller_component


class _ConfigLike(Protocol):
    name: str


class _ProcessorLike(Protocol):
    """Structural type for any scheduler-side task processor.

    Production uses ``oneiric.mcp.scheduler.WorkflowTaskProcessor`` (T19
    migrated it from ``oneiric.runtime.scheduler``). The protocol lets
    tests inject a lightweight fake without inheriting from the
    production class.
    """

    async def process(self, payload: dict[str, Any]) -> dict[str, Any]: ...


def _resolve_store(store: SubstrateStore | None) -> SubstrateStore:
    """Return a usable SubstrateStore, defaulting to ~/.oneiric/substrate."""
    if store is None:
        from pathlib import Path

        from oneiric.mcp.store import SubstrateStore as _SubstrateStore

        return _SubstrateStore(root=Path.home() / ".oneiric" / "substrate")
    return store


def _resolve_processor(processor: _ProcessorLike | None) -> _ProcessorLike | None:
    """Return the scheduler processor, preserving explicit None for the
    misconfiguration guard in :func:`_register_scheduler_tools`.

    The current resolver is a pass-through; future production loaders will
    build a processor from a :class:`WorkflowBridge` when ``processor`` is
    not supplied.
    """
    return processor


# ---- Health feed helpers (mcp-common aggregator adoption) ----

# Module-level Prometheus registry for health metrics. The mcp-common
# ``update_health_metrics`` helper binds its metrics to a caller-supplied
# registry; a dedicated registry here keeps the health metrics isolated
# from any /metrics endpoint the FastMCP server may later expose. The
# Phase 1.4 metric contract is:
#
#   health_feed_status{repo="oneiric", feed, status}      # gauge (0/1)
#   health_feed_errors_within_window{repo="oneiric", feed}
#   mcp_common_health_halflife_seconds{repo="oneiric"}
#   mcp_common_health_aggregate_duration_ms{repo="oneiric"}
#
# Operators expose this registry via a ``/metrics`` Starlette route if
# they want Prometheus to scrape it. The metrics are always updated on
# every /health request so the registry never goes stale.
import prometheus_client as _prom

_health_metrics_registry: _prom.CollectorRegistry = _prom.CollectorRegistry()


def _resolve_health_halflife() -> float:
    """Return the per-feed health halflife in seconds.

    Reads the ``HEALTH_FEED_HALFLIFE_SECONDS`` env var (default ``60``).
    The mcp-common default is 300s; the mcp-health-check-enrichment plan
    overrides to 60s per adopter so fresh servers recover from
    WARMING_UP quickly without 503-flickering k8s probes.
    """
    raw = os.environ.get("HEALTH_FEED_HALFLIFE_SECONDS", "60")
    try:
        return float(raw)
    except ValueError:
        return 60.0


def _record_feed_success(state: HealthFeedState, entities_count: int) -> None:
    """Wrap mcp-common's :func:`record_success` to also bump
    ``cycles_total`` and stamp the entity count.

    The mcp-common contract is that callers manage ``cycles_total``
    themselves (each successful or failed cycle increments it). For the
    oneiric WRITE substrate tools and ``oneiric_report_runtime``, a
    single tool invocation = one cycle, so the helper does the increment
    + entity update + state mutation in one place. The state carries
    whatever ``ingester_running`` its constructor set (see
    :func:`_resolve_feeds`): ``True`` for ``runtime_registry``, ``False``
    for the caller-driven feeds.
    """
    state.entities_count = entities_count
    state.last_updated_timestamp = time.time()
    state.cycles_total += 1
    record_success(state)


def _record_feed_error(state: HealthFeedState) -> None:
    """Wrap mcp-common's :func:`record_error` to also bump ``cycles_total``.

    Mirror of :func:`_record_feed_success` for the failure path.
    """
    state.cycles_total += 1
    record_error(state)


def _is_never_written(state: HealthFeedState) -> bool:
    """Return True when *state* has never recorded a cycle.

    :func:`_record_feed_error` bumps ``cycles_total`` without stamping
    ``last_updated_timestamp``, so an error-only feed is NOT never-written
    and participates in the aggregate like any other.
    """
    return state.cycles_total == 0 and state.last_updated_timestamp is None


def _idle_feed_entry() -> dict[str, Any]:
    """Return the Oneiric-local ``idle`` entry for a never-written feed.

    ``healthy: False`` is intentional — there is no producer to be
    healthy — and ``idle`` is not a
    :class:`mcp_common.health.feed.StatusValue` member, which is why the
    entry is spliced in only after the typed snapshot has been handed to
    :func:`update_health_metrics`.
    """
    return {
        "status": "idle",
        "healthy": False,
        "reason_codes": [_IDLE_REASON_CODE],
        "entities_count": 0,
        "last_updated_timestamp": None,
        "cycles_total": 0,
        "errors_total": 0,
    }


def _aggregate_health_status(
    states: dict[str, HealthFeedState],
) -> tuple[int, HealthSnapshot]:
    """Run the mcp-common aggregator and translate to ``(http_status, body)``.

    HTTP code mapping (per the mcp-health-check-enrichment plan REQ-HC-002):

    * ``HEALTHY`` → 200 (all feeds clean)
    * ``WARMING_UP`` → 200 (warm but slow = serving 200, not yet 503)
    * ``DEGRADED`` → 503 (recent error in window OR broken-before-first-success)
    * ``FAILED`` → 503 (ingester dead or feed unrecoverable)

    Side effect: emits per-feed metrics to :data:`_health_metrics_registry`
    so a /metrics endpoint can scrape the ``health_feed_status{repo=oneiric,
    feed, status}`` gauge (Phase 1.4 observability contract).

    Phase 1.5 wiring: also projects the lifespan-owned
    :class:`SignerFeedState` (from :mod:`oneiric.mcp.signer_feed`) into
    a :class:`HealthFeedState` and merges it into the aggregator input.
    The projection reads the live singleton so the aggregator's
    ``cycles_total`` and ``last_updated_timestamp`` always reflect the
    current signing surface state (per memory rule
    ``feedback-bodai-publisher-install-needs-cycle-credit``, the init
    bumps ``cycles_total = 1`` so this feed reports HEALTHY on first
    probe — without that, ``cycles_total == 0`` is FAILED).

    Plan #16 Task 8: a caller-driven feed (:data:`CALLER_DRIVEN_FEEDS`)
    that was never written has no producer to be unhealthy about, so it
    is excluded from the aggregate input and from the typed snapshot
    handed to :func:`update_health_metrics`; an Oneiric-local ``idle``
    entry is spliced into a copy of ``checks`` afterwards. The overall
    status and HTTP code are computed without those feeds while they
    remain never-written.
    """
    from time import perf_counter

    halflife = _resolve_health_halflife()
    start = perf_counter()
    # Phase 1.5: project the lifespan-owned SignerFeedState into the
    # aggregator's input. Read at probe time so cycles_total /
    # last_updated_timestamp always reflect the live state.
    signer_state = _get_signer_state_for_health()
    if signer_state is not None:
        manifest_dict = signer_state.manifest.as_dict()
        states = states | {
            "skills_signer": HealthFeedState(
                entities_count=manifest_dict["key_count"],
                last_updated_timestamp=signer_state.last_updated_timestamp,
                cycles_total=signer_state.cycles_total,
                errors_total=signer_state.errors_total,
                last_error_at=None,
                ingester_running=True,
            ),
        }
    idle_names = [
        name
        for name, state in states.items()
        if name in CALLER_DRIVEN_FEEDS and _is_never_written(state)
    ]
    idle = frozenset(idle_names)
    aggregate_states = {
        name: state for name, state in states.items() if name not in idle
    }
    snapshot = aggregate_feed_states(aggregate_states, halflife_seconds=halflife)
    duration_ms = (perf_counter() - start) * 1000.0
    status = snapshot["status"]
    http_code = 200 if status in (StatusValue.HEALTHY, StatusValue.WARMING_UP) else 503

    # Phase 1.4 observability: emit per-feed status + halflife + duration.
    # Best-effort: a metrics emission failure must not break the /health
    # route (operators rely on the HTTP code for k8s probes). The
    # narrow ``(ImportError, ValueError, TypeError, RuntimeError)``
    # set covers every realistic prometheus_client failure mode
    # (lazy import, label cardinality, registry conflicts).
    try:
        update_health_metrics(
            registry=_health_metrics_registry,
            snap=snapshot,
            repo="oneiric",
            halflife_seconds=halflife,
            duration_ms=duration_ms,
        )
    except (
        ImportError,
        ValueError,
        TypeError,
        RuntimeError,
    ) as exc:  # pragma: no cover - defensive
        _oneiric_get_logger("oneiric.mcp.health.metrics").warning(
            "health-metrics-emit-failed",
            extra={"component": "oneiric.mcp", "error": str(exc)},
        )
    if not idle_names:
        return http_code, snapshot
    # Metrics have already been emitted on the typed snapshot; the idle
    # entries are Oneiric-local and would break mcp-common's
    # ``verdict["status"].value`` read, so they go into a copy.
    checks: dict[str, Any] = dict(snapshot["checks"])
    for name in idle_names:
        checks[name] = _idle_feed_entry()
    body: HealthSnapshot = {**snapshot, "checks": checks}
    return http_code, body


async def _tool_annotations_check(mcp: FastMCP) -> dict[str, Any]:
    """Return the ``tool_annotations`` /health entry for *mcp*.

    Phase 4 of the fleet memory retrieval quality plan (REQ-FLEETMEM-004):
    every served tool should carry the four ``ToolAnnotations`` hints.
    ``collect_tool_annotations_health`` measures the server's
    ``tools/list`` (so mcp-common's ``ToolAnnotationsTransform`` has
    applied) and increments the ``mcp_common.tool.annotation_missing``
    counter on the private health registry with ``repo="oneiric"``.

    A measurement failure must not break ``/health``: it records a
    degraded entry with a reason code instead of raising.
    """
    from mcp_common.health.tool_annotations import (
        collect_tool_annotations_health,
    )

    try:
        entry = await collect_tool_annotations_health(
            mcp,
            registry=_health_metrics_registry,
            repo="oneiric",
        )
    except Exception as exc:  # noqa: BLE001 — health_probe: a measurement failure degrades the entry instead of breaking /health
        _oneiric_get_logger("oneiric.mcp.health.tool_annotations").warning(
            "tool-annotations-measure-failed",
            extra={"component": "oneiric.mcp", "error": str(exc)},
        )
        return {
            "name": _TOOL_ANNOTATIONS_FEED,
            "status": "degraded",
            "healthy": False,
            "reason_codes": ["tool_listing_failed"],
            "entities_count": 0,
            "last_updated_timestamp": None,
            "cycles_total": 0,
            "errors_total": 1,
            "annotated_count": 0,
            "total_count": 0,
            "missing_count": 0,
            "source": _TOOL_ANNOTATIONS_SOURCE,
        }
    return {**entry, "source": _TOOL_ANNOTATIONS_SOURCE}


def _merge_tool_annotations_entry(
    snapshot: HealthSnapshot,
    entry: dict[str, Any],
) -> tuple[int, dict[str, Any]]:
    """Splice *entry* into *snapshot* and recompute the top-level verdict.

    ``collect_tool_annotations_health`` returns an already-built entry
    whose verdict comes from its own single-feed aggregate (with the
    mcp-common default halflife), so the top-level ``status`` and
    ``reason_codes`` are rolled up here with the same worst-case severity
    ordering the mcp-common aggregator uses.
    """
    current_status = str(snapshot["status"])
    entry_status = str(entry.get("status", "degraded"))
    entry_codes = [str(code) for code in entry.get("reason_codes", [])]
    reason_codes = [str(code) for code in snapshot["reason_codes"]]

    entry_severity = _STATUS_SEVERITY.get(entry_status, _STATUS_SEVERITY["degraded"])
    current_severity = _STATUS_SEVERITY.get(
        current_status, _STATUS_SEVERITY["degraded"]
    )
    top_status = current_status
    if entry_severity > current_severity:
        top_status = entry_status
        reason_codes = entry_codes
    elif entry_severity == current_severity:
        for code in entry_codes:
            if code not in reason_codes:
                reason_codes.append(code)

    checks: dict[str, Any] = dict(snapshot["checks"])
    checks[_TOOL_ANNOTATIONS_FEED] = entry
    http_code = 200 if top_status in ("healthy", "warming_up") else 503
    return http_code, {
        "status": top_status,
        "checks": checks,
        "reason_codes": reason_codes,
    }


async def _aggregate_health_status_with_annotations(
    mcp: FastMCP,
    feeds: dict[str, HealthFeedState],
) -> tuple[int, dict[str, Any]]:
    """Aggregate the substrate feeds and add ``tool_annotations``.

    Async sibling of :func:`_aggregate_health_status` used by both
    ``GET /health`` and the ``oneiric_get_health`` MCP tool so the two
    surfaces keep serving one body. The annotation measurement is async
    (it lists the served tools); a failure degrades its entry rather
    than failing the probe.
    """
    entry = await _tool_annotations_check(mcp)
    _, snapshot = _aggregate_health_status(feeds)
    return _merge_tool_annotations_entry(snapshot, entry)


def _resolve_feeds(
    feeds: dict[str, HealthFeedState] | None = None,
) -> dict[str, HealthFeedState]:
    """Return per-route HealthFeedState map (settings/context/progress).

    ``runtime_registry`` has a producer (``oneiric_report_runtime``), so
    it is built with ``ingester_running=True`` and participates in the
    aggregate (REQ-RCR-011) — degraded until the first report since
    process start. The caller-driven feeds have no producer process, so
    they are built with ``ingester_running=False``: that matches
    ``scripts/launch_mcp.py::_build_warm_feeds``, so error-only and
    halflife behaviour agree across launch paths, and a never-written
    one is reported ``idle`` by :func:`_aggregate_health_status` instead
    of FAILED.

    The skills_signer feed is NOT in this dict — its SignerFeedState is
    projected to a HealthFeedState at /health probe time (see
    :func:`_aggregate_health_status`) so the projection always reads
    fresh state instead of a captured snapshot.
    """
    if feeds is None:
        feeds = {
            name: HealthFeedState(ingester_running=name not in CALLER_DRIVEN_FEEDS)
            for name in ("settings", "context", "progress", _RUNTIME_REGISTRY_FEED)
        }
    return feeds


def _resolve_adapter_registry(
    registry: OneiricAdapterRegistry | None,
) -> OneiricAdapterRegistry:
    """Return a usable OneiricAdapterRegistry (default ~/.oneiric/)."""
    if registry is None:
        from oneiric.mcp.adapter_registry import OneiricAdapterRegistry as _Reg

        return _Reg()
    return registry


def _get_signer_state_for_health() -> _SignerFeedState | None:
    """Return the lifespan-owned :class:`SignerFeedState`, if any.

    Used by the /health probe to project the signing feed into the
    mcp-common aggregator. Returns ``None`` pre-init so the aggregator
    simply omits the feed (HEALTHY on the remaining feeds is unaffected).
    """
    return _get_signer_feed_state()


def _register_substrate_tools(
    mcp: FastMCP,
    *,
    store: SubstrateStore,
    feeds: dict[str, HealthFeedState],
    service_name: str,
) -> None:
    """Register the 6 substrate tools (3 reads + 3 writes).

    T7-T12 batch: read_settings / write_settings / read_context /
    write_context / read_progress / write_progress. Every tool returns a
    dict-shaped payload. Only the WRITE tools record success/error on
    their feed: since Plan #16 Task 8 a read is not a producer cycle, and
    a read failure is not a feed error.
    """
    # ----- T7: read_settings -----

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_read_settings() -> dict[str, Any]:
        """Return the current settings record + history.

        Records no feed cycle (Plan #16 Task 8): a read is not a producer,
        and a read failure is not a feed error.
        """
        raw = store.read_settings()
        current = raw.get("current")
        history = list(raw.get("history", []))
        payload_version = current["payload"]["version"] if current else None
        return {
            "version": payload_version,
            "settings_version": payload_version,
            "current": current,
            "history": history,
            "history_total": len(history),
        }

    # ----- T8: write_settings -----

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_write_settings(
        version: str,
        source: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append a new ActiveSettings version record."""
        from oneiric.mcp.models import ActiveSettingsVersionIn

        feed = feeds["settings"]
        try:
            parsed = ActiveSettingsVersionIn(
                version=version, source=source, metadata=metadata
            )
            record = store.write_settings(parsed)
        except OSError, ValueError, TypeError:
            _record_feed_error(feed)
            raise
        _record_feed_success(feed, entities_count=1)
        return {"record_id": record["id"], "version": parsed.version}

    # ----- T9: read_context -----

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_read_context() -> dict[str, Any]:
        """Return the current ContextVersion per tenant + history.

        Records no feed cycle (Plan #16 Task 8): a read is not a producer,
        and a read failure is not a feed error.
        """
        raw = store.read_context()
        tenants_raw = raw.get("tenants", {}) or {}
        tenants: list[dict[str, Any]] = []
        for tenant_id, entry in tenants_raw.items():
            current = entry.get("current")
            history = list(entry.get("history", []))
            tenants.append(
                {
                    "tenant_id": tenant_id,
                    "current": current,
                    "history": history,
                    "history_total": len(history),
                }
            )
        return {"tenants": tenants, "tenant_total": len(tenants)}

    # ----- T10: write_context -----

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_write_context(
        tenant_id: str,
        version: str,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append a new ContextVersion record for the named tenant."""
        from oneiric.mcp.models import ContextVersionIn

        feed = feeds["context"]
        try:
            parsed = ContextVersionIn(
                tenant_id=tenant_id,
                version=version,
                kind=kind,
                metadata=metadata,
            )
            record = store.write_context(parsed.tenant_id, parsed)
        except OSError, ValueError, TypeError:
            _record_feed_error(feed)
            raise
        _record_feed_success(feed, entities_count=1)
        return {
            "record_id": record["id"],
            "tenant_id": parsed.tenant_id,
            "version": parsed.version,
        }

    # ----- T11: read_progress -----

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_read_progress() -> dict[str, Any]:
        """Return the progress snapshots per workflow.

        Records no feed cycle (Plan #16 Task 8): a read is not a producer,
        and a read failure is not a feed error.
        """
        raw = store.read_progress()
        workflows_raw = raw.get("workflows", {}) or {}
        workflows: list[dict[str, Any]] = []
        for workflow_id, entry in workflows_raw.items():
            snapshots = list(entry.get("snapshots", []))
            workflows.append(
                {
                    "workflow_id": workflow_id,
                    "snapshots": snapshots,
                    "snapshot_total": len(snapshots),
                }
            )
        return {
            "workflows": workflows,
            "workflow_total": len(workflows),
        }

    # ----- T12: write_progress -----

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_write_progress(
        workflow_id: str,
        stage: str,
        percent: int,
        note: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Append a new progress snapshot for the named workflow."""
        from oneiric.mcp.models import ProgressSnapshotIn

        feed = feeds["progress"]
        try:
            parsed = ProgressSnapshotIn(
                workflow_id=workflow_id,
                stage=stage,
                percent=percent,
                note=note,
                metadata=metadata,
            )
            record = store.write_progress(parsed)
        except OSError, ValueError, TypeError:
            _record_feed_error(feed)
            raise
        _record_feed_success(feed, entities_count=1)
        return {
            "record_id": record["id"],
            "workflow_id": parsed.workflow_id,
            "stage": parsed.stage,
            "percent": parsed.percent,
        }


def _register_scheduler_tools(
    mcp: FastMCP,
    *,
    processor: _ProcessorLike | None,
    service_name: str,
) -> None:
    """Register the ``schedule_task`` MCP tool (T13).

    The scheduler tool dispatches a workflow task by handing the assembled
    payload to ``processor.process(...)``. ``processor`` is mandatory: a
    None value is treated as a wiring error and raised loudly so the
    misconfiguration is observable at startup instead of silently surfacing
    as "tool not found" on the first call.
    """
    if processor is None:
        # silent-failure-hunter finding #1: silent skip → "tool not found"
        # at first call is unobservable at startup. Log loudly and raise
        # so the operator learns about the misconfiguration before the
        # first tool call.
        from oneiric.core.logging import get_logger

        logger = get_logger("oneiric.mcp.server")
        logger.error(
            "scheduler-processor-missing",
            extra={
                "component": "oneiric.mcp",
                "tool": "oneiric_schedule_task",
                "remediation": (
                    "Wire a WorkflowTaskProcessor in the production loader "
                    "before calling build_mcp_server()."
                ),
            },
        )
        raise RuntimeError(
            "schedule_task requires a processor; none supplied. "
            "Wire a WorkflowTaskProcessor before calling build_mcp_server()."
        )

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_schedule_task(
        workflow: str,
        context: dict[str, Any] | None = None,
        checkpoint: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Dispatch a workflow task to the scheduler."""
        payload: dict[str, Any] = {
            "workflow": workflow,
            "context": context or {},
            "checkpoint": checkpoint or {},
            "metadata": metadata or {},
        }
        return await processor.process(payload)


def _register_adapter_tools(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
    feeds: dict[str, HealthFeedState] | None = None,
) -> None:
    """Register the 8 ``adapter_registry`` + contract-info tools.

    Oneiric owns the adapter registry directly. Records persist to a local
    JSON file at ``~/.oneiric/adapter_registry.json`` and are exposed via
    standard MCP tools (no separate substrate HTTP service in the path).
    Permissions follow the mcp-common ``Permission`` enum (READ for
    queries, WRITE for ``oneiric_store_adapter`` and ``oneiric_report_runtime``).

    The registration is split across per-tool helpers so each helper
    stays under the project's ruff ``max-branches = 15`` ceiling
    (C901). The 8 helpers collectively register:

    - ``oneiric_get_contract_info`` (static contract payload)
    - 2 WRITE tools: ``oneiric_store_adapter``, ``oneiric_report_runtime``
    - 5 READ tools: ``oneiric_get_adapter``, ``oneiric_list_adapters``,
      ``oneiric_list_adapter_versions``, ``oneiric_validate_adapter``,
      ``oneiric_get_adapter_health``

    ``oneiric_report_runtime`` records one cycle per call on the
    ``runtime_registry`` feed when *feeds* carries that key (Plan #16
    Task 7); a map without it is tolerated. The other tools do not write
    to the ``settings`` / ``context`` / ``progress`` feeds (consistent
    with ``schedule_task``, which also lacks a per-tool feed) — adapter
    health stays observable through the ``oneiric_get_adapter_health``
    tool itself.
    """
    _register_contract_info_tool(mcp, service_name=service_name)
    _register_store_adapter_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )
    _register_report_runtime_tool(
        mcp,
        registry=registry,
        service_name=service_name,
        feeds=feeds,
    )
    _register_get_adapter_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )
    _register_list_adapters_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )
    _register_list_adapter_versions_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )
    _register_validate_adapter_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )
    _register_get_adapter_health_tool(
        mcp,
        registry=registry,
        service_name=service_name,
    )


def _register_contract_info_tool(mcp: FastMCP, *, service_name: str) -> None:
    """Register ``oneiric_get_contract_info`` (static contract payload)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_get_contract_info() -> dict[str, Any]:
        """Return the Oneiric MCP contract summary."""
        return {
            "ok": True,
            "server": {
                "name": service_name,
                "transport": "FastMCP HTTP",
                "http_endpoints": [
                    "/health",
                    "/metrics",
                ],
            },
            "tool_groups": {
                "substrate_state": [
                    "oneiric_read_settings",
                    "oneiric_write_settings",
                    "oneiric_read_context",
                    "oneiric_write_context",
                    "oneiric_read_progress",
                    "oneiric_write_progress",
                ],
                "scheduler": ["oneiric_schedule_task"],
                "adapter_registry": [
                    "store_adapter",
                    "get_adapter",
                    "list_adapters",
                    "list_adapter_versions",
                    "validate_adapter",
                    "get_adapter_health",
                    "report_runtime",
                ],
                "health": ["mcp-common health tools"],
            },
            "schema_versions": {
                "substrate": 1,
                "adapter_registry": 1,
            },
        }


def _register_store_adapter_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_store_adapter`` (catalog write)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_store_adapter(
        domain: str,
        key: str,
        provider: str,
        version: str,
        factory_path: str,
        config: dict[str, Any] | None = None,
        dependencies: list[str] | None = None,
        capabilities: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store or update an adapter record in the local registry."""
        try:
            adapter_id = await registry.store_adapter_async(
                domain=domain,
                key=key,
                provider=provider,
                version=version,
                factory_path=factory_path,
                config=config or {},
                dependencies=dependencies or [],
                capabilities=capabilities or [],
                metadata=metadata or {},
            )
        except (OSError, TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "adapter_id": adapter_id,
            "version": version,
            "message": f"Stored adapter {adapter_id} @ {version}",
        }


def _register_report_runtime_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
    feeds: dict[str, HealthFeedState] | None = None,
) -> None:
    """Register ``oneiric_report_runtime`` (runtime facts publisher).

    REQ-RCR-007: this is the ONE write tool that requires auth even on
    loopback. R5's reasoning: read-only probes (oneiric_get_adapter_health
    etc.) are loopback-trusted because worst case is a malicious local
    process reading the registry. A write tool that mutates the
    catalog-of-truth is different — a malicious local process can poison
    every component's runtime facts. ``allow_anonymous=False`` is the
    fail-closed exception to the literal ``allow_anonymous=True`` every
    other tool carries; a presented principal's exact ``Permission`` is
    still enforced on both paths.

    Plan #16 Task 7 adds three guards on top of the decorator, plus feed
    recording:

    * the body re-resolves the principal through the public
      ``resolve_principal()`` (contextvar first, FastMCP session state
      second) and raises ``AuthenticationRequiredError`` when there is
      none, so a call that bypasses ``@require_auth`` cannot write;
    * ``principal.subject`` must equal ``caller_component`` — a component
      may only publish its own facts;
    * ``(domain, key, provider)`` must fall inside the component's
      namespace (:func:`_report_namespace_allowed`).

    A successful report records one cycle on the ``runtime_registry``
    feed — when *feeds* carries that key — with the registry-wide
    ``entities_count``; a persist failure records a feed error. Identity
    rejections write nothing and record no cycle.
    """

    @mcp.tool()
    @require_auth(
        permission=Permission.WRITE, service_name=service_name, allow_anonymous=False
    )
    async def oneiric_report_runtime(
        domain: str,
        key: str,
        provider: str,
        runtime_facts: dict[str, Any],
        caller_component: str,
    ) -> dict[str, Any]:
        """Publish runtime facts for one adapter, auto-registering it.

        Identity (Plan #16 Task 7): a principal is required — the body
        re-checks it through ``resolve_principal()`` and raises
        ``AuthenticationRequiredError`` when there is none — and
        ``principal.subject`` must equal ``caller_component``. A
        mismatch returns
        ``{"success": False, "error": "caller_component_mismatch:
        principal=<sub> caller_component=<arg>"}`` and logs a warning;
        an id outside the component's namespace returns
        ``{"success": False, "error": "report_identity_mismatch"}`` and
        logs a warning. Neither writes, and neither records a feed cycle.

        An unknown ``(domain, key, provider)`` id is created as a full
        record with ``origin="reported"`` and
        ``reported_by=caller_component``; an existing record keeps its
        origin and its ``reported_by`` unless that was empty.

        Server-side sanitization is applied BEFORE persistence (see
        oneiric.mcp.adapter_registry._sanitize_runtime_facts): secret-
        shaped keys are replaced with "<redacted>" and URL userinfo is
        scrubbed. The list of redacted key paths is stored in
        runtime_facts.redacted_secrets.

        An audit record is emitted per call (REQ-RCR-008):
        ``runtime-audit caller_pid=<pid> caller_component=<str> domain=<d>
        key=<k> provider=<p> fact_count=<n> payload_sha256=<hex12>
        status=ok|fail reason=<str>``.

        Returns the adapter_id + fact_count + payload_sha256 (so the
        caller can correlate the audit log entry) plus ``created`` and
        the registry-wide ``entities_count``. ``payload_sha256`` is the
        first 12 hex chars of the SHA-256 over
        ``json.dumps(runtime_facts, sort_keys=True, separators=(",",
        ":"), ensure_ascii=False)`` and ``fact_count`` is
        ``len(runtime_facts)``. Any persist failure — a corrupt registry
        file included — returns
        ``{"success": False, "error": "persist_failed"}``, records a
        ``runtime_registry`` feed error, and never raises.
        """
        principal = await resolve_principal()
        if principal is None:
            # Defense in depth: @require_auth already refuses anonymous
            # callers, but the body must not write without a principal
            # even when it is reached directly.
            raise AuthenticationRequiredError(
                "Authentication required for oneiric_report_runtime"
            )
        if principal.subject != caller_component:
            _report_identity_logger.warning(
                "oneiric_report_runtime: caller_component_mismatch "
                "principal=%s caller_component=%s",
                principal.subject,
                caller_component,
            )
            return {
                "success": False,
                "error": (
                    "caller_component_mismatch: "
                    f"principal={principal.subject} "
                    f"caller_component={caller_component}"
                ),
            }
        if not _report_namespace_allowed(
            caller_component=caller_component,
            domain=domain,
            key=key,
            provider=provider,
        ):
            _report_identity_logger.warning(
                "oneiric_report_runtime: report_identity_mismatch "
                "caller_component=%s domain=%s key=%s provider=%s",
                caller_component,
                domain,
                key,
                provider,
            )
            return {"success": False, "error": "report_identity_mismatch"}

        payload_sha256 = _canonical_payload_sha256(runtime_facts)
        fact_count = len(runtime_facts)
        state = (feeds or {}).get(_RUNTIME_REGISTRY_FEED)
        audit_extra: dict[str, Any] = {
            "caller_pid": os.getpid(),
            "caller_component": caller_component,
            "domain": domain,
            "key": key,
            "provider": provider,
            "fact_count": fact_count,
            "payload_sha256": payload_sha256,
        }
        try:
            (
                adapter_id,
                created,
                entities_count,
            ) = await registry.record_runtime_facts_async(
                domain=domain,
                key=key,
                provider=provider,
                runtime_facts=runtime_facts,
                caller_component=caller_component,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — mcp_tool_handler: any persist failure is returned as persist_failed, never raised
            # A corrupt registry must not turn a report into a tool error.
            # Only the exception TYPE is audited — never the payload,
            # the settings, or a token.
            audit_extra["status"] = "fail"
            audit_extra["reason"] = type(exc).__name__
            _runtime_audit_logger.error("runtime-audit", extra=audit_extra)
            if state is not None:
                _record_feed_error(state)
            return {"success": False, "error": "persist_failed"}
        audit_extra["status"] = "ok"
        audit_extra["created"] = created
        audit_extra["entities_count"] = entities_count
        _runtime_audit_logger.info("runtime-audit", extra=audit_extra)
        if state is not None:
            _record_feed_success(state, entities_count=entities_count)
        return {
            "success": True,
            "adapter_id": adapter_id,
            "fact_count": fact_count,
            "payload_sha256": payload_sha256,
            "created": created,
            "entities_count": entities_count,
        }


def _register_get_adapter_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_get_adapter`` (catalog lookup)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_get_adapter(
        domain: str,
        key: str,
        provider: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve an adapter record from the local registry."""
        try:
            adapter = await registry.get_adapter_async(
                domain=domain, key=key, provider=provider, version=version
            )
        except (OSError, TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        if adapter is None:
            return {"success": False, "error": f"Adapter not found: {domain}:{key}"}
        return {"success": True, "adapter": adapter}


def _register_list_adapters_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_list_adapters`` (catalog enumeration with filters)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_list_adapters(
        domain: str | None = None,
        category: str | None = None,
    ) -> dict[str, Any]:
        """List adapter records with optional domain/category filters."""
        try:
            adapters = await registry.list_adapters_async(
                domain=domain, category=category
            )
        except (OSError, TypeError, ValueError) as exc:
            return {
                "success": False,
                "error": str(exc),
                "count": 0,
                "adapters": [],
            }
        return {
            "success": True,
            "count": len(adapters),
            "filters": {"domain": domain, "category": category},
            "adapters": adapters,
        }


def _register_list_adapter_versions_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_list_adapter_versions`` (version history)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_list_adapter_versions(
        domain: str,
        key: str,
        provider: str,
    ) -> dict[str, Any]:
        """List version history + current version for a single adapter."""
        try:
            versions = await registry.list_adapter_versions_async(
                domain=domain, key=key, provider=provider
            )
        except (OSError, TypeError, ValueError) as exc:
            return {
                "success": False,
                "error": str(exc),
                "count": 0,
                "versions": [],
            }
        return {"success": True, "count": len(versions), "versions": versions}


def _register_validate_adapter_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_validate_adapter`` (factory + deps validation)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_validate_adapter(
        domain: str,
        key: str,
        provider: str,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Validate an adapter record (factory import + deps + capabilities)."""
        try:
            result = await registry.validate_adapter_async(
                domain=domain, key=key, provider=provider, version=version
            )
        except (OSError, TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "validation": result}


def _register_get_adapter_health_tool(
    mcp: FastMCP,
    *,
    registry: OneiricAdapterRegistry,
    service_name: str,
) -> None:
    """Register ``oneiric_get_adapter_health`` (probe + merge registry/runtime/health)."""

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_get_adapter_health(
        domain: str,
        key: str,
        provider: str,
    ) -> dict[str, Any]:
        """Probe adapter health; merge catalog + runtime facts in response.

        Wire-shape change (Phase 1.6 of 2026-09-26 plan): response moves
        from {success, health: {…}} to {success, registry: {…}|null,
        runtime: {…}|null, health: {…}}. Additive — the existing
        ``health`` key is preserved (factory-import probe), and the
        ``registry`` (catalog record) + ``runtime`` (last pushed runtime
        facts) are new. Per pre-1.0 backcompat policy, existing
        consumers that read ``health`` keep working.
        """
        adapter = await registry.get_adapter_async(
            domain=domain, key=key, provider=provider
        )
        if adapter is None:
            return {
                "success": True,
                "registry": None,
                "runtime": None,
                "health": {
                    "healthy": False,
                    "error": f"Adapter not found: {domain}:{key}:{provider}",
                    "last_check": None,
                },
            }
        try:
            health = await registry.check_adapter_health_async(
                domain=domain, key=key, provider=provider
            )
        except (OSError, TypeError, ValueError) as exc:
            return {"success": False, "error": str(exc)}
        return {
            "success": True,
            "registry": adapter,
            "runtime": adapter.get("runtime_facts"),
            "health": health,
        }


def _register_health_route(mcp: FastMCP, *, feeds: dict[str, HealthFeedState]) -> None:
    """Register ``GET /health`` as a public HTTP route (REQ-004, T14).

    Uses FastMCP's ``@mcp.custom_route`` decorator which adds a route to
    the underlying Starlette app, bypassing the MCP tool layer. The route
    is therefore exempt from ``@require_auth`` and can be hit by k8s
    probes / load balancers without a bearer token.

    Per the mcp-health-check-enrichment plan (REQ-HC-002) the route
    returns 503 when the mcp-common aggregator reports
    ``DEGRADED`` or ``FAILED``; 200 for ``HEALTHY`` and ``WARMING_UP``
    (warm-but-slow = serving 200).
    """

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Request) -> JSONResponse:
        status_code, body = await _aggregate_health_status_with_annotations(mcp, feeds)
        return JSONResponse(content=body, status_code=status_code)


def _register_health_tool(
    mcp: FastMCP,
    *,
    feeds: dict[str, HealthFeedState],
    service_name: str,
) -> None:
    """Register the ``oneiric_get_health`` MCP tool (Phase 1.4, REQ-HC-001).

    Returns the canonical mcp-common :class:`HealthSnapshot` envelope
    (same data the ``GET /health`` HTTP route serves). The MCP tool
    shape is the same as the route body — operators and dashboards
    consume one shape across both surfaces.
    """

    @mcp.tool()
    @require_auth(
        permission=Permission.READ,
        service_name=service_name,
        allow_anonymous=True,
    )
    async def oneiric_get_health() -> dict[str, Any]:
        """Return the aggregated oneiric substrate health snapshot.

        Per the mcp-health-check-enrichment plan (Phase 1.4 REQ-HC-001),
        this is the MCP-tool surface for the same canonical
        ``HealthSnapshot`` that ``GET /health`` returns. The shape is::

            {
              "status": "healthy" | "warming_up" | "degraded" | "failed",
              "checks": {feed_name: {status, healthy, reason_codes}, ...},
              "reason_codes": [...],
            }

        Use the ``status`` field to drive alerting and the ``checks``
        map to localize which feed is degraded. ``healthy`` mirrors
        ``status == "healthy"`` for callers that prefer a boolean.

        Plan #16 Task 8: a caller-driven feed that was never written
        carries the Oneiric-local per-feed status ``"idle"`` (reason
        ``no_producer_caller_driven``, ``healthy: false``). It is
        excluded from the top-level ``status``, so treat an unknown
        per-feed status string as opaque rather than rebuilding a
        ``StatusValue`` from it.
        """
        _status_code, snapshot = await _aggregate_health_status_with_annotations(
            mcp, feeds
        )
        return snapshot


def build_mcp_server(
    config: _ConfigLike,
    *,
    auth_config: AuthConfig,
    providers: dict[str, IdentityProvider],
    store: SubstrateStore | None = None,
    processor: _ProcessorLike | None = None,
    health_feeds: dict[str, HealthFeedState] | None = None,
    adapter_registry: OneiricAdapterRegistry | None = None,
    seed_builtin_catalog: bool = True,
) -> FastMCP:
    """Construct the FastMCP server with the substrate + scheduler + adapter_registry tool surface.

    Args:
        config: OneiricMCPConfig (or any object with a .name attribute).
        auth_config: mcp-common AuthConfig. Auth is mandatory: a disabled
            ``auth_config`` raises ``RuntimeError`` before anything is
            registered. When enabled, the BearerTokenMiddleware is wired
            and each tool's ``@require_auth`` decorator carries its own
            literal ``allow_anonymous`` value — ``True`` everywhere
            except ``oneiric_report_runtime`` (``False``). A principal
            that IS presented always has its exact ``Permission``
            enforced, so ``allow_anonymous=True`` is not a bypass.
        providers: provider name -> IdentityProvider map. Must be
            non-empty: a server with auth enabled and no providers
            raises ``RuntimeError`` naming the config files to fix.
        store: SubstrateStore instance. Created lazily here if not
            supplied.
        processor: scheduler processor. None is a wiring error and
            raises ``RuntimeError`` at startup so the misconfiguration is
            observable before the first ``schedule_task`` call.
        health_feeds: injectable per-route HealthFeedState map for
            the /health route, including the ``runtime_registry`` feed
            ``oneiric_report_runtime`` records on. Created lazily here
            if not supplied.
        adapter_registry: OneiricAdapterRegistry instance for the
            adapter_registry tool group. Created lazily here if not
            supplied (defaults to ``~/.oneiric/adapter_registry.json``).
        seed_builtin_catalog: seed the resolved registry with the
            builtin adapter catalog at boot (idempotent upsert). Pass
            ``False`` for isolated tests that assert on exact registry
            contents. Seeding is best-effort: it never fails boot.
    """
    # Fail fast, separately and loudly, on the two ways a server could
    # come up without authentication. Launchd KeepAlive would restart-loop
    # on a raise, so the message names both config layers an operator can
    # edit instead of leaving them to guess.
    if not auth_config.enabled:
        raise RuntimeError(
            "Refusing to start: auth is disabled (auth.enabled is false). "
            "Oneiric's MCP server no longer starts without auth — every "
            "tool declares its own anonymous policy and "
            "oneiric_report_runtime is fail-closed. Set auth.enabled=true "
            "with a configured provider in ~/.config/oneiric/local.yaml "
            "or settings/oneiric.yaml."
        )
    if not providers:
        raise RuntimeError(
            "Refusing to start: auth is enabled but no identity providers "
            "are configured (auth.providers is empty). Configure at least "
            "one provider — e.g. providers.local_token: {type: "
            "local_token, tokens_file: ~/.oneiric/auth/tokens.json} — in "
            "~/.config/oneiric/local.yaml or settings/oneiric.yaml."
        )

    mcp = FastMCP(name=config.name)

    mcp.add_middleware(
        BearerTokenMiddleware(
            auth_config=auth_config,
            providers=providers,
        )
    )

    resolved_store = _resolve_store(store)
    resolved_feeds = _resolve_feeds(health_feeds)
    resolved_processor = _resolve_processor(processor)
    resolved_adapter_registry = _resolve_adapter_registry(adapter_registry)
    if seed_builtin_catalog:
        # Best-effort, synchronous, and inside one guard: a corrupt or
        # unwritable registry must never keep the server from starting.
        from oneiric.mcp.catalog_sync import sync_builtin_catalog

        try:
            created, updated = sync_builtin_catalog(resolved_adapter_registry)
        except Exception as exc:  # noqa: BLE001 — mcp_tool_handler: seeding must never fail server startup
            _oneiric_get_logger("oneiric.mcp.server").warning(
                "builtin-catalog-seed-failed",
                extra={"component": "oneiric.mcp", "error": str(exc)},
            )
        else:
            _oneiric_get_logger("oneiric.mcp.server").info(
                "builtin-catalog-seeded",
                extra={
                    "component": "oneiric.mcp",
                    "created": created,
                    "updated": updated,
                },
            )

    # Phase 1.5 wiring: install the lifespan-owned skills_signer feed
    # BEFORE registering the agents tools. The agents_tools factory's
    # ``sign`` callback reads the singleton via
    # ``oneiric.mcp.signer_feed.get_signer_feed_state()``; a None
    # state surfaces as a "signing failed" error envelope on get_agent.
    # The init bumps cycles_total = 1 (per
    # feedback-bodai-publisher-install-needs-cycle-credit) so the feed
    # is HEALTHY on first /health probe — without that, a fresh server
    # returns 503 from the mcp-common aggregator (cycles_total == 0
    # is FAILED).
    _init_signer_feed_state()
    _register_substrate_tools(
        mcp,
        store=resolved_store,
        feeds=resolved_feeds,
        service_name=auth_config.service_name,
    )
    _register_scheduler_tools(
        mcp,
        processor=resolved_processor,
        service_name=auth_config.service_name,
    )
    _register_adapter_tools(
        mcp,
        registry=resolved_adapter_registry,
        service_name=auth_config.service_name,
        feeds=resolved_feeds,
    )
    # Phase 3: register the server-published agents tools (oneiric-specialist
    # plus one per-domain specialist for every domain with >=2 providers).
    # The catalog is built at module load by agents_tools._build_catalog()
    # by walking oneiric/adapters/<domain>/; the body_loader synthesizes
    # a pointed body per domain at request time.
    _register_agents_tools(mcp)
    _register_health_route(mcp, feeds=resolved_feeds)
    _register_health_tool(
        mcp,
        feeds=resolved_feeds,
        service_name=auth_config.service_name,
    )

    return mcp


__all__ = ["build_mcp_server"]
