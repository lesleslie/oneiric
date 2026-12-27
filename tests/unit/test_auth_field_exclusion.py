"""Pin ``auth`` exclusion from the env-source chain (Phase 4.7a, Plan 16 Task 3).

``OneiricMCPAuthConfig`` is a Pydantic ``BaseModel``, so pydantic-settings
binds the ``auth:`` block from the YAML layers. The custom
``_AuthExcludingEnvSource`` / ``_AuthExcludingDotEnvSource`` still strip
``auth:`` (and ``profile:``) from the env/dotenv payloads, and the CLI applies
the ``ONEIRIC_AUTH_*`` overlay via ``OneiricMCPAuthConfig.from_env()`` at the
call site. ``settings.auth`` must therefore never see an env var — only the
YAML layers and the field default.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import BaseModel

from oneiric.core.config import OneiricSettings, load_settings
from oneiric.mcp.config import OneiricMCPAuthConfig


@pytest.fixture(autouse=True)
def _isolated_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every YAML layer out of these env-source tests.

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


def _clear_oneiric_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "ONEIRIC_CONFIG",
        "ONEIRIC_AUTH_ENABLED",
        "ONEIRIC_AUTH_DEFAULT_PROVIDER",
        "ONEIRIC_AUTH_TRUSTED_ISSUERS",
        "ONEIRIC_AUTH__ENABLED",
        "ONEIRIC_AUTH__DEFAULT_PROVIDER",
        "ONEIRIC_AUTH__TRUSTED_ISSUERS",
        "ONEIRIC_PROFILE",
    ):
        monkeypatch.delenv(key, raising=False)


class TestAuthFieldExclusion:
    def test_top_level_oneiric_auth_env_does_not_set_dict(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``ONEIRIC_AUTH=`` (top-level, no ``__`` delimiter) is the
        path the ``_AuthExcludingEnvSource`` blocks. pydantic-settings
        would otherwise try to JSON-decode the env var as a dict and
        coerce it into the model. Pin the top-level exclusion so the
        auth model stays at field defaults.
        """
        _clear_oneiric_env(monkeypatch)
        monkeypatch.setenv("ONEIRIC_AUTH", '{"enabled": true}')
        settings = OneiricSettings()
        assert settings.auth.enabled is False  # model default

    def test_auth_field_is_typed_pydantic_model(self) -> None:
        """The field is a Pydantic ``BaseModel`` — that is what lets the
        YAML layers bind ``auth:`` (Plan 16 Task 3).
        """
        settings = OneiricSettings()
        assert isinstance(settings.auth, OneiricMCPAuthConfig)
        assert isinstance(settings.auth, BaseModel)
        assert settings.auth.service_name == "oneiric"

    def test_from_env_overlay_is_the_sole_channel(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``ONEIRIC_AUTH_ENABLED`` (single-segment) is read by
        ``from_env()`` directly, not by pydantic-settings' env source.
        Pin both directions: env → model via from_env(), and
        settings.auth.enabled stays at default until the CLI overlays.
        """
        _clear_oneiric_env(monkeypatch)
        monkeypatch.setenv("ONEIRIC_AUTH_ENABLED", "true")
        # The bare-settings view must NOT pick this up.
        settings = OneiricSettings()
        assert settings.auth.enabled is False
        # The from_env() channel DOES pick it up.
        overlay = OneiricMCPAuthConfig.from_env(raw={})
        assert overlay.enabled is True

    def test_yaml_auth_block_binds_to_the_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A project-layer ``auth:`` block binds through the typed field.

        The YAML sources no longer strip ``auth:``; the CLI reads
        ``settings.auth`` and re-applies only the env overlay through
        ``from_env(settings.auth.model_dump())``.
        """
        _clear_oneiric_env(monkeypatch)
        settings_dir = tmp_path / "settings"
        settings_dir.mkdir()
        (settings_dir / "oneiric.yaml").write_text(
            "auth:\n  enabled: true\n  default_provider: oauth\n"
        )

        settings = load_settings(project_root=tmp_path, project_name="oneiric")

        assert settings.auth.enabled is True
        assert settings.auth.default_provider == "oauth"
        assert isinstance(settings.auth, OneiricMCPAuthConfig)
        # model_dump() is what the CLI hands to from_env(); it round-trips.
        assert OneiricMCPAuthConfig.from_env(settings.auth.model_dump()).enabled is True

    def test_nested_delimiter_env_does_not_leak_into_auth(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``ONEIRIC_AUTH__ENABLED=true`` must NOT flip settings.auth.enabled.

        Pydantic-settings' nested-delimiter resolution walks the
        ``auth`` field for subkeys (``auth.enabled``) even when
        ``get_field_value`` returns None for the top-level. The
        ``_AuthExcludingEnvSource.__call__`` post-process strips the
        ``auth:`` key so the model stays at defaults. Pins the
        plan §Phase 1 task 1.10 contract.
        """
        _clear_oneiric_env(monkeypatch)
        monkeypatch.setenv("ONEIRIC_AUTH__ENABLED", "true")
        settings = OneiricSettings()
        assert settings.auth.enabled is False

    def test_nested_delimiter_profile_does_not_leak(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``ONEIRIC_PROFILE=serverless`` must NOT raise ``SettingsError``.

        Without the post-hoc ``strip_auth`` on the env source, pydantic-
        settings tries to JSON-decode ``"serverless"`` for the complex
        ``profile`` field and raises. The strip drops ``profile:`` from
        the env payload; the CLI applies the profile via
        ``apply_profile_with_fallback`` at the call site.
        """
        _clear_oneiric_env(monkeypatch)
        monkeypatch.setenv("ONEIRIC_PROFILE", "serverless")
        settings = OneiricSettings()
        assert settings.profile.name == "default"
