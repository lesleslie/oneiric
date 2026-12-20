"""Unit tests for the Oneiric MCP launch wrapper's health-feed warm-up."""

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


class TestBuildWarmFeeds:
    """Every substrate feed in the /health body must be pre-warmed."""

    def test_all_four_substrate_feeds_are_pre_warmed(self) -> None:
        module = _load_launch_module()
        feeds: dict[str, Any] = module._build_warm_feeds()

        assert set(feeds) == {
            "settings",
            "context",
            "progress",
            "runtime_registry",
        }
        for feed in feeds.values():
            assert feed.cycles_total == 1
            assert feed.entities_count == 0
            assert feed.ingester_running is True
            assert feed.errors_within_window == 0
