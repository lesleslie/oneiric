"""Unit tests for the Oneiric MCP launch wrapper's health-feed construction.

Plan #16 Task 8: the launcher no longer fabricates a "ready to serve"
success cycle. A fresh feed must start never-written so ``/health`` can
tell the truth about it — ``runtime_registry`` has a producer
(``oneiric_report_runtime``) and reports degraded until the first report,
while the caller-driven feeds (``settings`` / ``context`` / ``progress``)
have no producer at all and are reported ``idle`` until a caller writes.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any


def _load_launch_module() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts" / "launch_mcp.py"
    spec = importlib.util.spec_from_file_location("oneiric_launch_mcp", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fresh_feeds_start_without_prewarmed_success() -> None:
    """No fabricated cycle: every feed starts never-written."""
    module = _load_launch_module()
    feeds: dict[str, Any] = module._build_warm_feeds()

    assert set(feeds) == {
        "settings",
        "context",
        "progress",
        "runtime_registry",
    }
    assert (
        feeds["runtime_registry"].cycles_total == 0
        and feeds["runtime_registry"].entities_count == 0
    )
    assert feeds["runtime_registry"].ingester_running is True
    assert all(
        feeds[name].ingester_running is False and feeds[name].cycles_total == 0
        for name in ("settings", "context", "progress")
    )
    # Never written: the idle predicate in oneiric.mcp.server keys on both.
    assert all(feed.last_updated_timestamp is None for feed in feeds.values())
    assert all(feed.errors_within_window == 0 for feed in feeds.values())
