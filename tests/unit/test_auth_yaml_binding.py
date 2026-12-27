"""Pin the YAML ``auth:`` binding for ``OneiricMCPAuthConfig`` (Plan 16 Task 3).

``OneiricMCPAuthConfig`` is a Pydantic ``BaseModel``, so the YAML layers bind
the ``auth:`` block (``settings/oneiric.yaml`` and the XDG layers) instead of
dropping it. The env/dotenv sources still exclude ``auth:`` — including the
nested ``ONEIRIC_AUTH__*`` form — so ``ONEIRIC_AUTH_*`` remains handled only by
:meth:`OneiricMCPAuthConfig.from_env`. ``profile:`` is still stripped from
every source.

Every test isolates the XDG layer (``XDG_CONFIG_HOME``) so the operator's live
``~/.config/oneiric/local.yaml`` can neither satisfy nor break an assertion.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from oneiric.core.config import load_settings
from oneiric.mcp.config import OneiricMCPAuthConfig

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMITTED_SETTINGS = REPO_ROOT / "settings" / "oneiric.yaml"

_ENV_KEYS = (
    "ONEIRIC_CONFIG",
    "ONEIRIC_AUTH",
    "ONEIRIC_AUTH_ENABLED",
    "ONEIRIC_AUTH_DEFAULT_PROVIDER",
    "ONEIRIC_AUTH_TRUSTED_ISSUERS",
    "ONEIRIC_AUTH__ENABLED",
    "ONEIRIC_AUTH__DEFAULT_PROVIDER",
    "ONEIRIC_AUTH__TRUSTED_ISSUERS",
    "ONEIRIC_PROFILE",
)


def _isolate_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the XDG layer at an empty directory and clear auth env vars."""
    xdg = tmp_path / "xdg"
    xdg.mkdir(exist_ok=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _copy_committed_settings(project_root: Path) -> None:
    (project_root / "settings").mkdir(parents=True, exist_ok=True)
    shutil.copy(COMMITTED_SETTINGS, project_root / "settings" / "oneiric.yaml")


def test_yaml_auth_block_binds_from_project_layer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The committed ``auth:`` block binds through the project YAML layer."""
    _isolate_layers(tmp_path, monkeypatch)
    _copy_committed_settings(tmp_path)

    settings = load_settings(project_name="oneiric", project_root=tmp_path)

    assert settings.auth.enabled is True
    assert settings.auth.service_name == "oneiric"
    assert settings.auth.default_provider == "local_token"
    assert settings.auth.trusted_issuers == ["oneiric-local"]
    assert settings.auth.providers["local_token"]["type"] == "local_token"
    # The path is bound verbatim; expansion belongs to the provider factory.
    assert (
        settings.auth.providers["local_token"]["tokens_file"]
        == "~/.oneiric/auth/tokens.json"
    )


def test_committed_settings_file_loads_and_live_shape_validates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The committed file loads, and the live ``auth:`` shape still validates."""
    _isolate_layers(tmp_path, monkeypatch)
    _copy_committed_settings(tmp_path)

    committed = load_settings(project_name="oneiric", project_root=tmp_path)
    assert isinstance(committed.auth, OneiricMCPAuthConfig)

    live_root = tmp_path / "live"
    (live_root / "settings").mkdir(parents=True)
    (live_root / "settings" / "oneiric.yaml").write_text(
        "auth:\n  enabled: false\n  service_name: oneiric\n  providers: {}\n"
    )

    live = load_settings(project_name="oneiric", project_root=live_root)
    assert live.auth.enabled is False
    assert live.auth.service_name == "oneiric"
    assert live.auth.providers == {}

    # The model itself accepts the live shape without a ValidationError.
    validated = OneiricMCPAuthConfig.model_validate(
        {"enabled": False, "service_name": "oneiric", "providers": {}}
    )
    assert validated.enabled is False
    assert validated.providers == {}


def test_xdg_local_auth_overrides_enabled_but_preserves_project_providers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An XDG ``auth:`` layer wins per key; the project providers survive."""
    _isolate_layers(tmp_path, monkeypatch)
    _copy_committed_settings(tmp_path)
    xdg_dir = tmp_path / "xdg" / "oneiric"
    xdg_dir.mkdir(parents=True)
    (xdg_dir / "local.yaml").write_text("auth:\n  enabled: false\n  providers: {}\n")

    settings = load_settings(project_name="oneiric", project_root=tmp_path)

    assert settings.auth.enabled is False
    assert settings.auth.providers["local_token"]["type"] == "local_token"


def test_env_auth_is_excluded_from_sources_including_nested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither ``ONEIRIC_AUTH_*`` nor ``ONEIRIC_AUTH__*`` reaches the field."""
    _isolate_layers(tmp_path, monkeypatch)

    monkeypatch.setenv("ONEIRIC_AUTH_ENABLED", "true")
    assert (
        load_settings(project_name="oneiric", project_root=tmp_path).auth.enabled
        is False
    )
    # The single-underscore form applies only inside from_env().
    assert OneiricMCPAuthConfig.from_env({"enabled": False}).enabled is True

    monkeypatch.delenv("ONEIRIC_AUTH_ENABLED")
    monkeypatch.setenv("ONEIRIC_AUTH__ENABLED", "true")
    settings = load_settings(project_name="oneiric", project_root=tmp_path)
    assert settings.auth.enabled is False
    # The nested form never binds — not through the sources, not through from_env.
    assert OneiricMCPAuthConfig.from_env(settings.auth.model_dump()).enabled is False


def test_profile_is_still_stripped_from_yaml_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``profile:`` stays out-of-band in both YAML and env sources."""
    _isolate_layers(tmp_path, monkeypatch)
    monkeypatch.setenv("ONEIRIC_PROFILE", "serverless")
    (tmp_path / "settings").mkdir()
    (tmp_path / "settings" / "oneiric.yaml").write_text(
        "profile:\n  name: serverless\napp:\n  name: from-yaml\n"
    )

    settings = load_settings(project_name="oneiric", project_root=tmp_path)

    assert settings.profile.name == "default"
    # The same YAML layer still binds its other keys.
    assert settings.app.name == "from-yaml"
