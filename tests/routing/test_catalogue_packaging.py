"""The provider catalogue travels in the wheel and stays overridable.

``oneiric.routing.load_catalogue`` reads the packaged defaults through
``importlib.resources``, so an installed Oneiric resolves models without a
source checkout. The operator layer (``~/.config/oneiric/local.yaml``) is
laid over those defaults.
"""

from __future__ import annotations

import zipfile
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from oneiric.routing import load_catalogue, resolve_model_id

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_CATALOGUE_PATH = "oneiric/settings/providers.yaml"


def _source_checkout() -> Path:
    """Return the project root, or skip when there is no checkout to build."""
    if not (_PROJECT_ROOT / "pyproject.toml").is_file():
        pytest.skip("no source checkout to build a wheel from")
    return _PROJECT_ROOT


def _build_wheel(tmp_path: Path) -> Path:
    """Build the project wheel the way a release does."""
    builders = pytest.importorskip("hatchling.builders.wheel")
    builder = builders.WheelBuilder(str(_source_checkout()))
    artifacts = list(builder.build(directory=str(tmp_path), versions=["standard"]))
    return Path(artifacts[0])


def _metadata_name(names: list[str]) -> str:
    """Return the wheel's METADATA path."""
    return next(name for name in names if name.endswith(".dist-info/METADATA"))


def test_catalogue_ships_in_the_wheel(tmp_path: Path) -> None:
    """The packaged catalogue must be discoverable without a source checkout."""
    wheel = _build_wheel(tmp_path)

    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        assert _CATALOGUE_PATH in names
        packaged = yaml.safe_load(archive.read(_CATALOGUE_PATH))
        metadata = archive.read(_metadata_name(names)).decode()

    source = yaml.safe_load((_source_checkout() / _CATALOGUE_PATH).read_text())
    assert packaged == source
    # The routing extra is optional: it must not become a hard requirement.
    assert not [
        line
        for line in metadata.splitlines()
        if line.startswith("Requires-Dist") and "pydantic-ai" in line
    ]


def test_packaged_catalogue_is_readable_through_importlib_resources() -> None:
    """``importlib.resources`` reads the catalogue that ships with the package."""
    resource = files("oneiric").joinpath("settings", "providers.yaml")

    data = yaml.safe_load(resource.read_text(encoding="utf-8"))

    assert "minimax-anthropic" in data["providers"]
    assert data["alias_map"]["claude-opus-5-5"] == "MiniMax-M4"


def test_xdg_override_layers_over_the_packaged_catalogue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``~/.config/oneiric/local.yaml`` overrides the packaged defaults."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    local = tmp_path / "oneiric" / "local.yaml"
    local.parent.mkdir()
    local.write_text("routing:\n  alias_map: {selection: overridden}\n")

    catalogue = load_catalogue(project_root=tmp_path)

    assert resolve_model_id("selection", catalogue) == "overridden"
    # The packaged defaults survive the override.
    assert resolve_model_id("claude-opus-5-5", catalogue) == "MiniMax-M4"
