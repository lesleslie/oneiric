"""Pin the ``auth`` field round-trip on ``OneiricSettings`` (Phase 4.7a).

``OneiricMCPAuthConfig`` became a Pydantic ``BaseModel`` in Plan 16 Task 3,
so the ``auth`` field no longer needs ``arbitrary_types_allowed=True`` and
the YAML layers can bind it. The round-trip through ``model_dump()`` /
``model_validate()`` must still preserve every field without coercion
errors, and the flag stays declared on ``OneiricSettings.model_config``
for the per-project subclasses in ``build_settings`` and any downstream
subclass that declares a non-Pydantic field.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel
from pydantic_settings import SettingsConfigDict

from oneiric.core.config import OneiricSettings
from oneiric.mcp.config import OneiricMCPAuthConfig


@pytest.fixture(autouse=True)
def _isolated_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every YAML layer out of these model round-trip tests.

    The committed project layer and the operator's XDG layer both bind
    ``auth:`` now, so a bare ``OneiricSettings()`` is no longer a
    pure-defaults constructor.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("ONEIRIC_CONFIG", raising=False)
    monkeypatch.setattr(
        OneiricSettings,
        "oneiric_project_root",
        tmp_path / "empty-project",
        raising=False,
    )


class TestArbitraryTypesRoundTrip:
    def test_auth_default_is_pydantic_model(self) -> None:
        settings = OneiricSettings()
        assert isinstance(settings.auth, OneiricMCPAuthConfig)
        assert isinstance(settings.auth, BaseModel)

    def test_model_dump_preserves_auth(self) -> None:
        settings = OneiricSettings()
        dumped = settings.model_dump()
        assert "auth" in dumped
        # ``model_dump`` returns the model as a dict. Verify the
        # structural shape round-trips.
        assert isinstance(dumped["auth"], dict)
        assert dumped["auth"]["enabled"] is False
        assert dumped["auth"]["service_name"] == "oneiric"
        assert dumped["auth"]["default_provider"] is None
        assert dumped["auth"]["trusted_issuers"] == []
        assert dumped["auth"]["providers"] == {}

    def test_model_validate_round_trip(self) -> None:
        settings = OneiricSettings()
        dumped = settings.model_dump()
        # Re-validate from the dumped dict — must succeed and yield
        # the same observable shape.
        rebuilt = OneiricSettings.model_validate(dumped)
        assert isinstance(rebuilt.auth, OneiricMCPAuthConfig)
        assert rebuilt.auth.enabled is False
        assert rebuilt.auth.service_name == "oneiric"
        assert rebuilt.auth.default_provider is None
        assert rebuilt.auth.trusted_issuers == []
        assert rebuilt.auth.providers == {}

    def test_auth_field_no_longer_requires_the_arbitrary_types_flag(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The flag stays declared, but the auth field builds without it.

        ``OneiricSettings.model_config`` keeps
        ``arbitrary_types_allowed=True``; a subclass that drops it still
        constructs, because ``OneiricMCPAuthConfig`` is a Pydantic model.
        """
        assert OneiricSettings.model_config.get("arbitrary_types_allowed") is True

        class _Strict(OneiricSettings):
            model_config = SettingsConfigDict(arbitrary_types_allowed=False)

        settings = _Strict()
        assert isinstance(settings.auth, OneiricMCPAuthConfig)
