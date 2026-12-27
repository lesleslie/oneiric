"""Seed Oneiric's adapter registry from the builtin adapter catalog.

``builtin_adapter_metadata()`` is the resolver's view of every adapter
Oneiric ships. This module projects that view into declared registry
entries — domain ``"adapter"``, key ``category``, provider ``provider`` —
and upserts them through
:meth:`oneiric.mcp.adapter_registry.OneiricAdapterRegistry.sync_declared`.

Builtin ids live in their own namespace: ``adapter/<category>/<provider>``
in report-argument (slash) form and
``adapter:<category>:<provider>`` in registry storage. Component runtime
reports use ``engine/``, ``agent/`` and ``component/`` ids and never
collide with them.

The catalog is a *catalog*: it records what Oneiric ships. It does not
participate in resolution — ``Resolver`` / ``AdapterBridge`` still pick
candidates from their own registrations.
"""

from __future__ import annotations

import logging
from typing import Any

from oneiric.adapters.bootstrap import builtin_adapter_metadata
from oneiric.core.metadata import settings_model_path
from oneiric.core.security import split_import_path
from oneiric.mcp.adapter_registry import (
    AdapterRegistryCorruptError,
    OneiricAdapterRegistry,
)

logger = logging.getLogger(__name__)

BUILTIN_DOMAIN = "adapter"

__all__ = ["BUILTIN_DOMAIN", "builtin_catalog_entries", "sync_builtin_catalog"]


def _dotted_factory_path(factory: Any) -> str | None:
    """Return the dotted ``module.Attr`` import path, or ``None``.

    ``AdapterMetadata.factory`` is either a ``module: Attr`` /
    ``module.Attr`` string — real builtins use the colon form, some with
    a space after the colon — or a callable. Strings are normalized
    through :func:`split_import_path`; callables become
    ``module.qualname``. Anything underivable (a bare name, a lambda, a
    partial) returns ``None`` so the entry can be skipped with a warning.
    """
    if isinstance(factory, str):
        module_path, attr = split_import_path(factory)
    else:
        module_path = getattr(factory, "__module__", None)
        attr = getattr(factory, "__qualname__", None)
    if not isinstance(module_path, str) or not module_path:
        return None
    if not isinstance(attr, str) or not attr:
        return None
    if "<" in module_path or "<" in attr or ":" in module_path or ":" in attr:
        return None
    if " " in module_path or " " in attr:
        return None
    return f"{module_path}.{attr}"


def _dotted_settings_model(settings_model: Any) -> str | None:
    """Return the dotted settings-model path, or ``None`` when underivable."""
    raw = settings_model_path(settings_model)
    if not isinstance(raw, str) or not raw:
        return None
    module_path, attr = split_import_path(raw)
    if not module_path or not attr or ":" in attr or " " in attr:
        return None
    return f"{module_path}.{attr}"


def builtin_catalog_entries() -> list[dict[str, Any]]:
    """Project ``builtin_adapter_metadata()`` into declared registry entries.

    Ids are unique by ``(domain, key, provider)`` — the first entry wins
    and a duplicate is skipped with a warning. Entries whose factory path
    cannot be derived are skipped with a warning too: seeding must never
    fail boot. ``metadata`` carries JSON primitives only (the ``factory``
    / ``health`` callables and any class object are excluded), and
    ``factory_path`` is always the dotted, importable form.
    """
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for metadata in builtin_adapter_metadata():
        factory_path = _dotted_factory_path(metadata.factory)
        if factory_path is None:
            logger.warning(
                "catalog_sync: skipping builtin %s/%s — factory path underivable",
                metadata.category,
                metadata.provider,
            )
            continue
        identity = (BUILTIN_DOMAIN, metadata.category, metadata.provider)
        if identity in seen:
            logger.warning(
                "catalog_sync: skipping duplicate builtin id %s:%s:%s", *identity
            )
            continue
        seen.add(identity)

        entry_metadata: dict[str, Any] = {
            "category": metadata.category,
            "requires_secrets": bool(metadata.requires_secrets),
        }
        # Absent keys stay absent so a re-seed never overwrites a user
        # value with null.
        if metadata.description is not None:
            entry_metadata["description"] = metadata.description
        if metadata.owner is not None:
            entry_metadata["owner"] = metadata.owner
        settings_path = _dotted_settings_model(metadata.settings_model)
        if settings_path is not None:
            entry_metadata["settings_model"] = settings_path

        entries.append(
            {
                "domain": BUILTIN_DOMAIN,
                "key": metadata.category,
                "provider": metadata.provider,
                "version": metadata.version or "unknown",
                "factory_path": factory_path,
                "capabilities": list(metadata.capabilities),
                "dependencies": [],
                "metadata": entry_metadata,
            }
        )
    return entries


def sync_builtin_catalog(registry: OneiricAdapterRegistry) -> tuple[int, int]:
    """Seed *registry* with the builtin catalog; return ``(created, updated)``.

    Synchronous and idempotent: a second call over an unchanged catalog
    returns ``(0, 0)`` and writes nothing. A corrupt registry is left
    untouched — the corrupt error is logged and ``(0, 0)`` is returned,
    so boot survives and the operator's file is never overwritten.
    """
    entries = builtin_catalog_entries()
    try:
        created, updated = registry.sync_declared(entries)
    except AdapterRegistryCorruptError as exc:
        logger.warning(
            "catalog_sync: builtin catalog seeding skipped — registry is corrupt (%s)",
            exc,
        )
        return 0, 0
    logger.info(
        "catalog_sync: builtin catalog synced (%d entries, %d created, %d updated)",
        len(entries),
        created,
        updated,
    )
    return created, updated
