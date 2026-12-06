from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from pydantic import BaseModel

from oneiric.core.metadata import (
    build_metadata,
    register_metadata,
    resolve_settings_model,
    settings_model_path,
)


class ExampleSettings(BaseModel):
    enabled: bool = True


@dataclass
class _CandidateLike:
    value: dict[str, Any]

    def to_candidate(self) -> dict[str, Any]:
        return self.value


def test_settings_model_path_handles_type_and_none() -> None:
    assert (
        settings_model_path(ExampleSettings)
        == f"{ExampleSettings.__module__}.ExampleSettings"
    )
    assert settings_model_path(None) is None


def test_build_metadata_filters_empty_values() -> None:
    metadata = build_metadata(
        {"a": 1, "b": None, "c": [], "d": {}, "e": False},
        {"f": "ok", "g": None, "h": []},
    )

    assert metadata == {"a": 1, "e": False, "f": "ok"}


def test_register_metadata_registers_candidates_and_logs() -> None:
    class ResolverMock:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, list[dict[str, Any]], dict[str, Any]]] = []

        def register_from_pkg(
            self, package_name, package_path, candidates, *, priority=None
        ):
            self.calls.append(
                (
                    package_name,
                    package_path,
                    list(candidates),
                    {"priority": priority},
                )
            )

    class LoggerMock:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, Any]]] = []

        def info(self, key, **kwargs):
            self.calls.append((key, kwargs))

    resolver = ResolverMock()
    logger = LoggerMock()
    items = [
        _CandidateLike({"name": "alpha"}),
        _CandidateLike({"name": "beta"}),
    ]

    register_metadata(
        resolver,  # ty: ignore[invalid-argument-type]
        "pkg.name",
        "pkg/path",
        items,
        priority=7,
        logger=logger,
        log_key="metadata-registered",
    )

    assert resolver.calls == [
        ("pkg.name", "pkg/path", [{"name": "alpha"}, {"name": "beta"}], {"priority": 7})
    ]
    assert logger.calls == [
        ("metadata-registered", {"package": "pkg.name", "count": 2})
    ]


class TestResolveSettingsModel:
    """resolve_settings_model() imports a declared settings model."""

    def test_resolves_dotted_path(self) -> None:
        # Imported inside the test: another test pops ``oneiric.core.config``
        # from ``sys.modules``, so the module-level class object can be a
        # different object from the one a fresh import returns.
        from oneiric.core.config import AppConfig

        assert resolve_settings_model("oneiric.core.config.AppConfig") is AppConfig

    def test_resolves_colon_path(self) -> None:
        from oneiric.core.config import AppConfig

        assert resolve_settings_model("oneiric.core.config:AppConfig") is AppConfig

    def test_rejects_malformed_path(self) -> None:
        assert resolve_settings_model("") is None
        assert resolve_settings_model("AppConfig") is None
        assert resolve_settings_model("oneiric.core.config.") is None

    def test_rejects_path_outside_the_allowlist(self) -> None:
        assert resolve_settings_model("os.system") is None

    def test_rejects_blocked_module(self) -> None:
        assert resolve_settings_model("subprocess.Popen") is None

    def test_rejects_unimportable_module(self) -> None:
        assert resolve_settings_model("oneiric.no.such.module.Model") is None

    def test_rejects_attribute_that_is_not_a_model(self) -> None:
        assert resolve_settings_model("oneiric.core.metadata.build_metadata") is None

    def test_honours_a_custom_allowlist(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("ONEIRIC_FACTORY_ALLOWLIST", "some.other.package.")

        assert resolve_settings_model("oneiric.core.config.AppConfig") is None
