"""Regression tests for the ("adapter", "vector") provider pin.

AgentDB registers with priority 600 and pgvector with 450, so an unpinned
``use("vector")`` resolves to AgentDB. The fleet intends pgvector for the
warm tier, so ``settings/oneiric.yaml`` pins the slot the same way queue is
pinned. Per-call ``provider="agentdb"`` still opts into AgentDB.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from oneiric.adapters.bootstrap import register_builtin_adapters
from oneiric.core.config import load_settings, resolver_settings_from_config
from oneiric.core.resolution import Resolver, ResolverSettings

REPO_ROOT = Path(__file__).resolve().parents[3]
PIN_FILE = REPO_ROOT / "settings" / "oneiric.yaml"

ADAPTER_DOMAIN = "adapter"
VECTOR_KEY = "vector"
PINNED_PROVIDER = "pgvector"


def _resolver(selection: str | None = None) -> Resolver:
    settings = (
        ResolverSettings(selections={ADAPTER_DOMAIN: {VECTOR_KEY: selection}})
        if selection is not None
        else ResolverSettings()
    )
    resolver = Resolver(settings=settings)
    register_builtin_adapters(resolver)
    return resolver


def test_pin_file_declares_pgvector_for_vector() -> None:
    raw: dict[str, Any] = yaml.safe_load(PIN_FILE.read_text()) or {}
    selections = (raw.get("adapters") or {}).get("selections") or {}
    assert selections.get(VECTOR_KEY) == PINNED_PROVIDER


def test_pgvector_pin_reaches_the_resolver_through_settings_chain() -> None:
    settings = load_settings(project_root=REPO_ROOT)
    assert settings.adapters.selections.get(VECTOR_KEY) == PINNED_PROVIDER

    resolver_settings = resolver_settings_from_config(settings)
    assert resolver_settings.selection_for(ADAPTER_DOMAIN, VECTOR_KEY) == (
        PINNED_PROVIDER
    )


def test_pgvector_pin_is_load_bearing() -> None:
    candidate = _resolver().resolve(ADAPTER_DOMAIN, VECTOR_KEY)
    assert candidate is not None
    assert candidate.provider != PINNED_PROVIDER


def test_pinned_resolution_returns_pgvector() -> None:
    candidate = _resolver(PINNED_PROVIDER).resolve(ADAPTER_DOMAIN, VECTOR_KEY)
    assert candidate is not None
    assert candidate.provider == PINNED_PROVIDER
