"""Oneiric's adapter registry.

Owns the canonical adapter catalog and persists records to a local JSON
file at ``~/.oneiric/adapter_registry.json`` (or a configurable root via
the ``root=`` constructor argument). The MCP server in
``oneiric/mcp/server.py`` exposes these records through the
``oneiric_store_adapter`` / ``oneiric_get_adapter`` /
``oneiric_list_adapters`` / ``oneiric_list_adapter_versions`` /
``oneiric_validate_adapter`` / ``oneiric_get_adapter_health`` /
``oneiric_report_runtime`` tools, which other Bodai components call via
MCP to discover adapters without importing Oneiric directly.

Design follows the SubstrateStore pattern (``oneiric/mcp/store.py``):

- JSON-file persistence under a configurable root directory
- ``threading.Lock`` for concurrent-safe reads/writes (each public method
  releases the GIL via ``asyncio.to_thread`` so the event loop is not
  blocked on disk I/O)
- Dataclass-based state (no Pydantic — the registry is internal-only)

The ``AdapterRecord`` shape preserves ``version_history`` (capped at 10
entries), ``health_status``, ``last_health_check``, ``env``, and the
``factory_path`` / ``capabilities`` / ``metadata`` fields so cross-
component consumers (Mahavishnu, Akosha, Crackerjack, Session-Buddy)
keep their shape expectations stable.
"""

from __future__ import annotations

import importlib
import json
import logging
import operator
import os
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from oneiric.core.atomic import atomic_write_text

logger = logging.getLogger(__name__)


class AdapterRegistryCorruptError(ValueError):
    """The on-disk registry document could not be parsed.

    Raised by :meth:`OneiricAdapterRegistry._load` for invalid JSON or a
    non-dict **top-level** document. A single malformed *entry* is not
    corrupt — those are still skipped with a warning. No writer may
    overwrite a corrupt document: the load-modify-save methods re-raise
    this instead of writing.
    """


_REDACTED = "<redacted>"
_SECRET_KEY_RE = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key|credential|auth)"
)
# Captures the scheme + "://" so we can strip ``userinfo@`` from URLs.
_URL_USERINFO_RE = re.compile(r"^([a-z][a-z0-9+.\-]*://)[^@/\s]+@", re.IGNORECASE)


def _scrub_value(value: Any, path: str) -> Any:
    """Walk ``value`` (dict/list/str) and return a sanitized copy.

    The same shape is preserved. Strings have URL userinfo stripped;
    dict keys matching the secret pattern have their value replaced
    with :data:`_REDACTED`. Lists are walked element-by-element with
    indexed paths (``items[0]``). Non-string scalars are returned as-is.
    """
    if isinstance(value, dict):
        return {
            k: (
                _REDACTED
                if _SECRET_KEY_RE.search(k)
                else _scrub_value(v, f"{path}.{k}" if path else k)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item, f"{path}[{i}]") for i, item in enumerate(value)]
    if isinstance(value, str):
        return _URL_USERINFO_RE.sub(r"\1***@", value)
    return value


def _collect_redacted_paths(value: Any, path: str, out: list[str]) -> None:
    """Recursively record dotted paths whose key matches the secret pattern."""
    if isinstance(value, dict):
        for k, v in value.items():
            child = f"{path}.{k}" if path else k
            if _SECRET_KEY_RE.search(k):
                out.append(child)
            else:
                _collect_redacted_paths(v, child, out)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _collect_redacted_paths(item, f"{path}[{i}]", out)


def _sanitize_runtime_facts(runtime_facts: dict[str, Any]) -> dict[str, Any]:
    """Replace secret-shaped values with ``"<redacted>"``; scrub URL userinfo.

    REQ-RCR-008 contract: the caller (oneiric_report_runtime MCP tool)
    passes runtime_facts straight through; this function runs BEFORE
    persistence on the registry side so callers cannot bypass it. The
    list of dotted paths whose values were redacted is attached to
    the returned dict under ``redacted_secrets``.

    The input dict is NOT mutated; a new sanitized copy is returned.
    """
    redacted: list[str] = []
    _collect_redacted_paths(runtime_facts, "", redacted)
    sanitized = _scrub_value(runtime_facts, "")
    if redacted:
        sanitized["redacted_secrets"] = redacted
    return sanitized


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _import_factory(factory_path: str) -> tuple[Any, Any]:
    """Import a factory path and return (module, class)."""
    module_path, class_name = factory_path.rsplit(".", 1)
    # nosem: python.lang.security.audit.non-literal-import.non-literal-import
    module = importlib.import_module(module_path)
    return module, getattr(module, class_name)


def _declared_identity(entry: Any) -> tuple[str, str, str] | None:
    """Return ``(domain, key, provider)`` for a declared entry, else ``None``.

    A declared entry without a complete identity is skipped with a
    warning rather than failing the whole sync — seeding must never fail
    boot.
    """
    if isinstance(entry, dict):
        domain = entry.get("domain")
        key = entry.get("key")
        provider = entry.get("provider")
        if (
            isinstance(domain, str)
            and domain
            and isinstance(key, str)
            and key
            and isinstance(provider, str)
            and provider
        ):
            return domain, key, provider
    logger.warning(
        "adapter_registry: skipping declared entry without (domain, key, provider): %r",
        entry,
    )
    return None


@dataclass
class AdapterRecord:
    """Persistent adapter record."""

    domain: str
    key: str
    provider: str
    version: str
    factory_path: str
    config: dict[str, Any] = field(default_factory=dict)
    dependencies: list[str] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    env: str | None = None
    version_history: list[dict[str, Any]] = field(default_factory=list)
    health_status: str = "unknown"
    last_health_check: str | None = None
    runtime_facts: dict[str, Any] = field(default_factory=dict)
    # Provenance (Plan #16 Task 6). "builtin" | "stored" | "reported";
    # "unknown" for a record written before the field existed.
    origin: str = "unknown"
    runtime_reported_at: str | None = None
    reported_by: str | None = None
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)

    @property
    def adapter_id(self) -> str:
        return f"{self.domain}:{self.key}:{self.provider}"

    def update_version(
        self,
        *,
        new_version: str,
        changelog: str,
        factory_path: str,
        config: dict[str, Any],
        dependencies: list[str],
        capabilities: list[str],
        **metadata_updates: Any,
    ) -> None:
        """Append current state to history, then apply new version."""
        self.version_history.append(
            {
                "version": self.version,
                "updated_at": self.updated_at,
                "changelog": changelog,
                "state": {
                    "factory_path": self.factory_path,
                    "config": self.config.copy(),
                    "capabilities": self.capabilities.copy(),
                    "dependencies": self.dependencies.copy(),
                },
            }
        )
        # Cap history at 10 entries.
        if len(self.version_history) > 10:
            self.version_history.pop(0)
        self.version = new_version
        self.factory_path = factory_path
        self.config = config.copy()
        self.dependencies = dependencies.copy()
        self.capabilities = capabilities.copy()
        if metadata_updates:
            self.metadata = self.metadata | metadata_updates
        self.updated_at = _now_iso()

    def to_dict(self) -> dict[str, Any]:
        """Return the public dict shape."""
        return {
            "schema_version": 1,
            "domain": self.domain,
            "key": self.key,
            "provider": self.provider,
            "version": self.version,
            "factory_path": self.factory_path,
            "config": self.config,
            "dependencies": self.dependencies,
            "capabilities": self.capabilities,
            "metadata": self.metadata,
            "env": self.env,
            "adapter_id": self.adapter_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "health_status": self.health_status,
            "last_health_check": self.last_health_check,
            "runtime_facts": self.runtime_facts,
            "origin": self.origin,
            "runtime_reported_at": self.runtime_reported_at,
            "reported_by": self.reported_by,
        }


class OneiricAdapterRegistry:
    """JSON-file backed adapter registry.

    All public methods are coroutines so MCP tool handlers can ``await``
    them without blocking the event loop, but the underlying I/O is
    synchronous JSON. Each public method releases the GIL via
    ``asyncio.to_thread`` so we don't block the event loop on a slow disk.
    The ``threading.Lock`` inside guarantees serialized reads/writes
    (same as SubstrateStore).
    """

    SCHEMA_VERSION = 1

    def __init__(self, root: Path | None = None) -> None:
        self._root = root or (Path.home() / ".oneiric")
        self._path = self._root / "adapter_registry.json"
        self._root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._root, 0o700)
        except OSError:
            logger.debug("adapter_registry: chmod 0o700 failed on %s", self._root)
        self._lock = threading.Lock()
        self._corrupt_error: AdapterRegistryCorruptError | None = None
        try:
            self._adapters: dict[str, AdapterRecord] = self._load()
        except AdapterRegistryCorruptError as exc:
            # Boot must not fail on a corrupt file, and nothing may
            # overwrite it: record the state, start empty, and let every
            # writer refuse until the document parses again.
            logger.error(
                "adapter_registry: %s is corrupt (%s); starting empty and "
                "refusing to write",
                self._path,
                exc,
            )
            self._corrupt_error = exc
            self._adapters = {}

    # ----- persistence -----

    def _load(self) -> dict[str, AdapterRecord]:
        """Read the on-disk document into records.

        Raises:
            AdapterRegistryCorruptError: invalid JSON or a non-dict
                top-level document. Individual malformed entries are
                skipped with a warning instead.
        """
        if not self._path.exists():
            return {}
        try:
            raw = json.loads(self._path.read_text())
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AdapterRegistryCorruptError(
                f"adapter_registry: {self._path} is not valid JSON: {exc}"
            ) from exc
        except OSError as exc:
            # Unreadable is not "corrupt": keep the pre-existing
            # treat-as-empty behavior rather than refusing every write.
            logger.warning(
                "adapter_registry: could not read %s (%s); treating as empty",
                self._path,
                exc,
            )
            return {}
        if not isinstance(raw, dict):
            raise AdapterRegistryCorruptError(
                f"adapter_registry: {self._path} top-level document is "
                f"{type(raw).__name__}, expected a JSON object"
            )
        out: dict[str, AdapterRecord] = {}
        for adapter_id, entry in raw.items():
            if not isinstance(entry, dict):
                logger.warning(
                    "adapter_registry: skipping malformed entry %s (not an object)",
                    adapter_id,
                )
                continue
            try:
                out[adapter_id] = AdapterRecord(
                    domain=entry["domain"],
                    key=entry["key"],
                    provider=entry["provider"],
                    version=entry.get("version", "1.0.0"),
                    factory_path=entry.get("factory_path", ""),
                    config=entry.get("config", {}),
                    dependencies=entry.get("dependencies", []),
                    capabilities=entry.get("capabilities", []),
                    metadata=entry.get("metadata", {}),
                    env=entry.get("env"),
                    version_history=entry.get("version_history", []),
                    health_status=entry.get("health_status", "unknown"),
                    last_health_check=entry.get("last_health_check"),
                    runtime_facts=entry.get("runtime_facts", {}),
                    origin=entry.get("origin") or "unknown",
                    runtime_reported_at=entry.get("runtime_reported_at"),
                    reported_by=entry.get("reported_by"),
                    created_at=entry.get("created_at", _now_iso()),
                    updated_at=entry.get("updated_at", _now_iso()),
                )
            except KeyError:
                logger.warning(
                    "adapter_registry: skipping malformed entry %s", adapter_id
                )
        return out

    def _reload_locked(self) -> None:
        """Re-read the document from disk; propagate a corrupt one.

        The caller must hold ``self._lock``. A document that no longer
        parses raises before anything is written, so a corrupt file is
        never clobbered; a document repaired since construction clears
        the stored error.
        """
        self._adapters = self._load()
        self._corrupt_error = None

    def _save(self) -> None:
        if self._corrupt_error is not None:
            raise self._corrupt_error
        serialized = {
            aid: {
                "domain": rec.domain,
                "key": rec.key,
                "provider": rec.provider,
                "version": rec.version,
                "factory_path": rec.factory_path,
                "config": rec.config,
                "dependencies": rec.dependencies,
                "capabilities": rec.capabilities,
                "metadata": rec.metadata,
                "env": rec.env,
                "version_history": rec.version_history,
                "health_status": rec.health_status,
                "last_health_check": rec.last_health_check,
                "runtime_facts": rec.runtime_facts,
                "origin": rec.origin,
                "runtime_reported_at": rec.runtime_reported_at,
                "reported_by": rec.reported_by,
                "created_at": rec.created_at,
                "updated_at": rec.updated_at,
            }
            for aid, rec in self._adapters.items()
        }
        atomic_write_text(self._path, json.dumps(serialized, indent=2, default=str))

    # ----- async public API -----

    async def store_adapter_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
        version: str,
        factory_path: str,
        config: dict[str, Any],
        dependencies: list[str],
        capabilities: list[str],
        metadata: dict[str, Any],
    ) -> str:
        """Store or update an adapter; returns adapter_id."""
        import asyncio

        def _do() -> str:
            with self._lock:
                adapter_id = f"{domain}:{key}:{provider}"
                existing = self._adapters.get(adapter_id)
                if existing is not None:
                    changelog = (
                        metadata.get("changelog", "Manual update")
                        if isinstance(metadata, dict)
                        else "Manual update"
                    )
                    extra_meta = (
                        {k: v for k, v in metadata.items() if k != "changelog"}
                        if isinstance(metadata, dict)
                        else {}
                    )
                    existing.update_version(
                        new_version=version,
                        changelog=changelog,
                        factory_path=factory_path,
                        config=config,
                        dependencies=dependencies,
                        capabilities=capabilities,
                        **extra_meta,
                    )
                else:
                    self._adapters[adapter_id] = AdapterRecord(
                        domain=domain,
                        key=key,
                        provider=provider,
                        version=version,
                        factory_path=factory_path,
                        config=config.copy(),
                        dependencies=dependencies.copy(),
                        capabilities=capabilities.copy(),
                        metadata=metadata.copy() if metadata else {},
                        origin="stored",
                    )
                self._save()
                return adapter_id

        return await asyncio.to_thread(_do)

    async def get_adapter_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str | None = None,
        version: str | None = None,
    ) -> dict[str, Any] | None:
        """Retrieve an adapter (latest matching if no provider/version)."""
        import asyncio

        def _do() -> dict[str, Any] | None:
            with self._lock:
                if provider:
                    rec = self._adapters.get(f"{domain}:{key}:{provider}")
                    return rec.to_dict() if rec else None
                matches = [
                    rec.to_dict()
                    for aid, rec in self._adapters.items()
                    if aid.startswith(f"{domain}:{key}:")
                ]
                if not matches:
                    return None
                if version:
                    for match in matches:
                        if match["version"] == version:
                            return match
                    return None
                return matches[0]

        return await asyncio.to_thread(_do)

    async def list_adapters_async(
        self,
        *,
        domain: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        """List adapters with optional filters."""
        import asyncio

        def _do() -> list[dict[str, Any]]:
            with self._lock:
                results: list[dict[str, Any]] = []
                for rec in self._adapters.values():
                    payload = rec.to_dict()
                    if domain and payload["domain"] != domain:
                        continue
                    if category:
                        rec_category = (payload.get("metadata") or {}).get("category")
                        if rec_category is None and payload["domain"] == "adapter":
                            # Seeded builtins carry metadata["category"];
                            # a record written before that key existed
                            # falls back to its key.
                            rec_category = payload["key"]
                        if rec_category != category:
                            continue
                    results.append(payload)
                return results

        return await asyncio.to_thread(_do)

    async def list_adapter_versions_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
    ) -> list[dict[str, Any]]:
        """Return version history + current version for an adapter."""
        import asyncio

        def _do() -> list[dict[str, Any]]:
            with self._lock:
                rec = self._adapters.get(f"{domain}:{key}:{provider}")
                if rec is None:
                    return []
                history: list[dict[str, Any]] = [
                    {
                        "version": entry["version"],
                        "updated_at": entry["updated_at"],
                        "changelog": entry.get("changelog", ""),
                    }
                    for entry in rec.version_history
                ]
                history.append(
                    {
                        "version": rec.version,
                        "updated_at": rec.updated_at,
                        "changelog": "Current version",
                    }
                )
                history.sort(key=operator.itemgetter("updated_at"), reverse=True)
                return history

        return await asyncio.to_thread(_do)

    async def validate_adapter_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
        version: str | None = None,
    ) -> dict[str, Any]:
        """Validate an adapter's factory import + deps + capabilities."""
        adapter = await self.get_adapter_async(
            domain=domain, key=key, provider=provider, version=version
        )
        if not adapter:
            return {
                "valid": False,
                "errors": [f"Adapter not found: {domain}:{key}:{provider}"],
                "warnings": [],
            }

        errors: list[str] = []
        warnings: list[str] = []

        try:
            _import_factory(adapter["factory_path"])
        except ImportError as exc:
            errors.append(f"Factory path not importable: {exc}")
        except AttributeError as exc:
            errors.append(f"Factory class not found: {exc}")
        except (OSError, TypeError, ValueError) as exc:
            errors.append(f"Factory validation error: {exc}")

        for dep in adapter.get("dependencies", []):
            parts = dep.split(":")[:2] if ":" in dep else (None, dep)
            dep_domain, dep_key = parts[0], parts[1]
            dep_adapter = await self.get_adapter_async(
                domain=dep_domain or domain,
                key=dep_key,
            )
            if not dep_adapter:
                warnings.append(f"Dependency not found: {dep}")

        if not adapter.get("capabilities"):
            warnings.append("No capabilities declared")

        return {"valid": not errors, "errors": errors, "warnings": warnings}

    async def check_adapter_health_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
    ) -> dict[str, Any]:
        """Probe adapter health by importing its factory; records result."""
        import asyncio

        def _do() -> dict[str, Any]:
            with self._lock:
                rec = self._adapters.get(f"{domain}:{key}:{provider}")
                if rec is None:
                    return {
                        "healthy": False,
                        "error": "Adapter not found",
                        "last_check": None,
                    }
                rec.last_health_check = _now_iso()
                try:
                    _import_factory(rec.factory_path)
                    rec.health_status = "healthy"
                    healthy_payload: dict[str, Any] = {
                        "healthy": True,
                        "last_check": rec.last_health_check,
                        "status": rec.health_status,
                    }
                    self._save()
                    return healthy_payload
                except Exception as exc:  # noqa: BLE001 — health_probe: any factory import failure records adapter unhealthy
                    rec.health_status = "unhealthy"
                    unhealthy_payload: dict[str, Any] = {
                        "healthy": False,
                        "last_check": rec.last_health_check,
                        "status": rec.health_status,
                        "error": str(exc),
                    }
                    self._save()
                    return unhealthy_payload

        return await asyncio.to_thread(_do)

    async def count_async(self) -> int:
        """Return the number of stored adapters."""
        import asyncio

        def _do() -> int:
            with self._lock:
                return len(self._adapters)

        return await asyncio.to_thread(_do)

    async def set_runtime_facts_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
        runtime_facts: dict[str, Any],
    ) -> str:
        """Persist runtime facts on an existing adapter; return adapter_id.

        REQ-RCR-008: caller MUST have a catalog entry first (call
        :meth:`store_adapter_async` before this tool). The
        ``runtime_facts`` dict is sanitized server-side via
        :func:`_sanitize_runtime_facts` BEFORE persistence — secret-
        shaped keys are replaced with ``"<redacted>"`` and URL userinfo
        is scrubbed. The list of redacted paths is attached at
        ``runtime_facts["redacted_secrets"]``.

        An audit record is emitted by the caller (oneiric_report_runtime
        MCP tool) per REQ-RCR-008 — see ``_register_report_runtime_tool``.

        Raises:
            KeyError: no catalog entry exists for
                ``(domain, key, provider)``. The caller converts this
                into ``{"success": False, "error": ...}``.
        """
        import asyncio

        sanitized = _sanitize_runtime_facts(runtime_facts)

        def _do() -> str:
            with self._lock:
                adapter_id = f"{domain}:{key}:{provider}"
                rec = self._adapters.get(adapter_id)
                if rec is None:
                    raise KeyError(f"Adapter not found: {adapter_id}")
                rec.runtime_facts = sanitized
                rec.updated_at = _now_iso()
                self._save()
                return adapter_id

        return await asyncio.to_thread(_do)

    # ----- declared-catalog sync + reported runtime facts -----

    def sync_declared(self, entries: Sequence[dict[str, Any]]) -> tuple[int, int]:
        """Upsert declared catalog entries; return ``(created, updated)``.

        Synchronous by design: the whole load-modify-save cycle runs in
        one ``self._lock`` critical section, so a concurrent report
        (which takes the same lock) can never interleave and lose an
        entry. Async callers go through :meth:`sync_declared_async`.

        Only the declared fields (``version``, ``factory_path``,
        ``capabilities``, ``dependencies``, merged ``metadata``) and an
        ``origin`` normalization count as changes. ``config``, ``env``,
        ``version_history``, ``runtime_facts``, ``runtime_reported_at``,
        ``reported_by``, ``health_status``, ``last_health_check`` and
        ``created_at`` are preserved, and nothing is ever deleted. New
        entries get ``origin="builtin"``; an existing ``origin`` of
        ``""``/``"unknown"`` normalizes to ``"builtin"`` while a
        non-empty one (``"stored"``, ``"reported"``) is preserved.

        Raises:
            AdapterRegistryCorruptError: the on-disk document does not
                parse. Nothing is written.
        """
        created = 0
        updated = 0
        with self._lock:
            self._reload_locked()
            for entry in entries:
                identity = _declared_identity(entry)
                if identity is None:
                    continue
                domain, key, provider = identity
                adapter_id = f"{domain}:{key}:{provider}"
                declared_version = entry.get("version") or "unknown"
                declared_factory = entry.get("factory_path") or ""
                declared_capabilities = list(entry.get("capabilities") or [])
                declared_dependencies = list(entry.get("dependencies") or [])
                declared_metadata = dict(entry.get("metadata") or {})

                existing = self._adapters.get(adapter_id)
                if existing is None:
                    self._adapters[adapter_id] = AdapterRecord(
                        domain=domain,
                        key=key,
                        provider=provider,
                        version=declared_version,
                        factory_path=declared_factory,
                        capabilities=declared_capabilities,
                        dependencies=declared_dependencies,
                        metadata=declared_metadata,
                        origin="builtin",
                    )
                    created += 1
                    continue

                changed = False
                if existing.version != declared_version:
                    existing.version = declared_version
                    changed = True
                if existing.factory_path != declared_factory:
                    existing.factory_path = declared_factory
                    changed = True
                if existing.capabilities != declared_capabilities:
                    existing.capabilities = declared_capabilities
                    changed = True
                if existing.dependencies != declared_dependencies:
                    existing.dependencies = declared_dependencies
                    changed = True
                existing_metadata = (
                    existing.metadata if isinstance(existing.metadata, dict) else {}
                )
                merged_metadata = {**existing_metadata, **declared_metadata}
                if merged_metadata != existing.metadata:
                    existing.metadata = merged_metadata
                    changed = True
                if existing.origin in ("", "unknown"):
                    existing.origin = "builtin"
                    changed = True
                if changed:
                    existing.updated_at = _now_iso()
                    updated += 1
            if created or updated:
                self._save()
        return created, updated

    async def sync_declared_async(
        self, entries: Sequence[dict[str, Any]]
    ) -> tuple[int, int]:
        """Await :meth:`sync_declared` on a worker thread (one hop)."""
        import asyncio

        return await asyncio.to_thread(self.sync_declared, entries)

    def _record_runtime_locked(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
        runtime_facts: dict[str, Any],
        caller_component: str,
    ) -> tuple[str, bool, int]:
        """Auto-register + persist facts; return ``(id, created, count)``.

        ``runtime_facts`` must already be sanitized by the caller.
        """
        with self._lock:
            self._reload_locked()
            adapter_id = f"{domain}:{key}:{provider}"
            record = self._adapters.get(adapter_id)
            created = record is None
            if record is None:
                record = AdapterRecord(
                    domain=domain,
                    key=key,
                    provider=provider,
                    version="unknown",
                    factory_path="",
                    origin="reported",
                    reported_by=caller_component,
                )
                self._adapters[adapter_id] = record
            elif not record.reported_by:
                record.reported_by = caller_component
            record.runtime_facts = runtime_facts
            record.runtime_reported_at = _now_iso()
            record.updated_at = _now_iso()
            entities_count = sum(
                1 for rec in self._adapters.values() if rec.runtime_facts
            )
            self._save()
            return adapter_id, created, entities_count

    async def record_runtime_facts_async(
        self,
        *,
        domain: str,
        key: str,
        provider: str,
        runtime_facts: dict[str, Any],
        caller_component: str,
    ) -> tuple[str, bool, int]:
        """Auto-register (when unknown) and persist sanitized runtime facts.

        Returns ``(adapter_id, created, entities_count)`` from one locked
        critical section; ``entities_count`` is the number of records
        whose ``runtime_facts`` dict is non-empty, computed in that same
        section. An unknown id is created as a full record (every legacy
        key at its default) with ``origin="reported"`` and
        ``reported_by=caller_component``; an existing record keeps its
        ``origin`` and its ``reported_by`` unless that was empty.

        Raises:
            AdapterRegistryCorruptError: the on-disk document does not
                parse. Nothing is written.
        """
        import asyncio

        sanitized = _sanitize_runtime_facts(runtime_facts)
        return await asyncio.to_thread(
            self._record_runtime_locked,
            domain=domain,
            key=key,
            provider=provider,
            runtime_facts=sanitized,
            caller_component=caller_component,
        )

    async def count_with_runtime_facts_async(self) -> int:
        """Count records whose ``runtime_facts`` dict is non-empty."""
        import asyncio

        def _do() -> int:
            with self._lock:
                return sum(1 for rec in self._adapters.values() if rec.runtime_facts)

        return await asyncio.to_thread(_do)


__all__ = [
    "AdapterRecord",
    "AdapterRegistryCorruptError",
    "OneiricAdapterRegistry",
    "_sanitize_runtime_facts",
]
