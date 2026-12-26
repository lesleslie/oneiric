"""The provider catalogue schema and the legacy loader's whole-file validation.

The operator file may declare providers that never join the live
``fallback_chain`` -- ``runpod_public`` is the shipped example. Every
declaration is validated when the chain is built, so a field
``ProviderConfig`` cannot model fails at load time instead of the first
time something asks for that provider.

The catalogue also carries the task-routing keys, and those are matched
without regard to case: the shipped file spells the categories in upper
case, a caller may ask in lower case.
"""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import pytest
from pydantic import ValidationError

from oneiric.adapters.llm.config import LLMSettings, ProviderConfig

_TEMPLATE_FIELDS = (
    "    endpoint_id_env: RUNPOD_PUBLIC_ENDPOINT_ID\n"
    "    base_url_template: 'https://api.runpod.ai/v2/{endpoint_id}/v1'\n"
)
_RUNPOD_PUBLIC = "    name: runpod_public\n    require_auth: false\n" + _TEMPLATE_FIELDS


def _write_catalogue(tmp_path: Path, runpod_public: str, chain: str = "local") -> Path:
    """Write an operator file with one chain provider and a runpod_public block."""
    path = tmp_path / "models.yaml"
    path.write_text(
        f"fallback_chain: [{chain}]\n"
        "providers:\n"
        "  local: {name: local, require_auth: false}\n"
        "  runpod_public:\n" + runpod_public
    )
    return path


def test_catalogue_loads_a_provider_with_template_fields(tmp_path: Path) -> None:
    """A provider carrying endpoint_id_env must not raise on construction."""
    path = _write_catalogue(tmp_path, _RUNPOD_PUBLIC, chain="local, runpod_public")

    enabled = LLMSettings.from_yaml(path).get_enabled_providers()

    assert [provider.name for provider in enabled] == ["local", "runpod_public"]
    runpod = enabled[1]
    assert runpod.endpoint_id_env == "RUNPOD_PUBLIC_ENDPOINT_ID"
    assert runpod.base_url_template == "https://api.runpod.ai/v2/{endpoint_id}/v1"


def test_off_chain_provider_with_template_fields_is_not_activated(
    tmp_path: Path,
) -> None:
    """A well-formed declaration outside fallback_chain is validated, not enrolled."""
    path = _write_catalogue(tmp_path, _RUNPOD_PUBLIC)

    settings = LLMSettings.from_yaml(path)

    assert [provider.name for provider in settings.get_enabled_providers()] == ["local"]


@pytest.mark.parametrize("enabled", [True, False])
def test_malformed_off_chain_provider_fails_whole_file_validation(
    tmp_path: Path, enabled: bool
) -> None:
    """A declaration outside fallback_chain is validated like any other."""
    path = _write_catalogue(
        tmp_path,
        f"    name: runpod_public\n"
        f"    enabled: {str(enabled).lower()}\n"
        "    misspelled: true\n",
    )
    settings = LLMSettings.from_yaml(path)

    with pytest.raises(ValidationError, match="misspelled"):
        settings.get_enabled_providers()


def test_malformed_chain_member_still_fails(tmp_path: Path) -> None:
    """Whole-file validation does not lose the chain member's own failure."""
    path = tmp_path / "models.yaml"
    path.write_text(
        "fallback_chain: [local]\n"
        "providers:\n"
        "  local: {name: local, misspelled: true}\n"
    )

    with pytest.raises(ValidationError, match="misspelled"):
        LLMSettings.from_yaml(path).get_enabled_providers()


def test_shipped_catalogue_declares_the_openai_leg() -> None:
    """The packaged catalogue owns the openai leg and its fallback model id.

    The packaged file is served by ``oneiric.routing.load_catalogue``,
    whose ``ProviderSpec`` models ``wire_format``; this pins the
    declaration the legacy loader reads.
    """
    shipped = files("oneiric").joinpath("settings", "providers.yaml")

    settings = LLMSettings.from_yaml(str(shipped))

    assert settings.providers["openai"]["models"]["fallback"] == "gpt-6-luna"
    assert "openai" in settings.fallback_chain
    runpod = settings.providers["runpod_public"]
    assert runpod["endpoint_id_env"] == "RUNPOD_PUBLIC_ENDPOINT_ID"
    assert runpod["base_url_template"] == "https://api.runpod.ai/v2/{endpoint_id}/v1"


def test_task_routing_key_matches_regardless_of_case() -> None:
    """A lowercase task type must find an upper-case catalogue key."""
    provider = ProviderConfig(task_routing={"CODE_GENERATION": "MiniMax-M4"})

    assert provider.resolve_task_routing("code_generation") == "MiniMax-M4"
    assert provider.resolve_task_routing("CODE_GENERATION") == "MiniMax-M4"
    assert provider.resolve_task_routing("not_a_task") is None
