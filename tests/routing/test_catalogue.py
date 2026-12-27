from pathlib import Path

import pytest
from pydantic import ValidationError

from oneiric.adapters.llm.config import LLMSettings, ProviderConfig
from oneiric.routing import (
    Catalogue,
    Surface,
    load_catalogue,
    resolve_model_id,
    resolve_provider,
    resolve_task_model,
)


def test_packaged_routes_are_surface_specific(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("MINIMAX_API_KEY", "test-minimax")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    catalogue = load_catalogue()
    assert resolve_task_model("sImPlE", catalogue) == "MiniMax-M3.1-Flash"
    assert resolve_task_model("code_review", catalogue) == "MiniMax-M4"
    assert resolve_task_model("not_configured", catalogue) is None
    assert resolve_model_id("claude-haiku-5-5", catalogue) == "MiniMax-M3.1-Flash"
    assert resolve_model_id("claude-opus-5-5", catalogue) == "MiniMax-M4"
    assert resolve_model_id("unknown", catalogue) == "unknown"
    assert (
        resolve_provider("claude-opus-5-5", Surface.ANTHROPIC, catalogue).name
        == "minimax-anthropic"
    )
    assert (
        resolve_provider("MiniMax-M4", Surface.OPENAI, catalogue).name
        == "minimax-openai"
    )
    assert resolve_provider("gpt-6-luna", Surface.OPENAI, catalogue).name == "openai"
    with pytest.raises(LookupError, match="anthropic"):
        resolve_provider("gpt-6-luna", Surface.ANTHROPIC, catalogue)


def test_xdg_override_is_partial_and_does_not_consume_other_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    local = tmp_path / "oneiric" / "local.yaml"
    local.parent.mkdir()
    local.write_text(
        "logging: {level: DEBUG}\n"
        "routing:\n"
        "  providers:\n"
        "    minimax-anthropic:\n"
        "      task_routing: {simple: DeepSeek-Flash}\n"
        "    openai: {enabled: false}\n"
    )
    catalogue = load_catalogue()
    assert resolve_task_model("SIMPLE", catalogue) == "DeepSeek-Flash"
    assert resolve_task_model("CODE_REVIEW", catalogue) == "MiniMax-M4"
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    with pytest.raises(LookupError, match="gpt-6-luna"):
        resolve_provider("gpt-6-luna", Surface.OPENAI, catalogue)


def test_provider_requires_runtime_credentials_and_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("RUNPOD_API_KEY", raising=False)
    monkeypatch.delenv("RUNPOD_PUBLIC_ENDPOINT_ID", raising=False)
    local = tmp_path / "oneiric" / "config.yaml"
    local.parent.mkdir()
    local.write_text("routing: {providers: {runpod_public: {enabled: true}}}\n")
    catalogue = load_catalogue()
    with pytest.raises(LookupError):
        resolve_provider("endpoint-default", Surface.OPENAI, catalogue)
    monkeypatch.setenv("RUNPOD_API_KEY", "test-runpod")
    with pytest.raises(LookupError):
        resolve_provider("endpoint-default", Surface.OPENAI, catalogue)
    monkeypatch.setenv("RUNPOD_PUBLIC_ENDPOINT_ID", "test-endpoint")
    provider = resolve_provider("endpoint-default", Surface.OPENAI, catalogue)
    assert provider.base_url == "https://api.runpod.ai/v2/test-endpoint/v1"
    assert provider.api_key.get_secret_value() == "test-runpod"
    assert "test-runpod" not in repr(provider)


def test_invalid_template_is_rejected_before_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("RUNPOD_API_KEY", "test-runpod")
    monkeypatch.setenv("RUNPOD_PUBLIC_ENDPOINT_ID", "test-endpoint")
    local = tmp_path / "oneiric" / "local.yaml"
    local.parent.mkdir()
    local.write_text(
        "routing:\n  providers:\n    runpod_public:\n"
        "      enabled: true\n"
        "      base_url_template: 'https://{endpoint_id}.example.com/v1'\n"
    )
    with pytest.raises(ValueError, match="path segment"):
        resolve_provider("endpoint-default", Surface.OPENAI, load_catalogue())


def test_explicit_project_settings_and_xdg_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.chdir(root.parent)
    files = (
        root / "settings/oneiric.yml",
        root / "settings/oneiric.yaml",
        root / "settings/local.yaml",
        xdg / "oneiric/config.yaml",
        xdg / "oneiric/local.yaml",
    )
    for index, path in enumerate(files):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"routing: {{alias_map: {{selection: choice-{index}, marker-{index}: present}}}}\n"
        )
        catalogue = load_catalogue(project_root=root)
        assert resolve_model_id("selection", catalogue) == f"choice-{index}"
    catalogue = load_catalogue()
    assert "marker-0" not in catalogue.alias_map and "marker-3" in catalogue.alias_map


def test_legacy_loader_validates_off_chain_without_activating_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "models.yaml"
    path.write_text(
        "fallback_chain: [local]\nproviders:\n"
        "  local: {name: local, require_auth: false}\n"
        "  runpod_public:\n"
        "    endpoint_id_env: RUNPOD_PUBLIC_ENDPOINT_ID\n"
        "    base_url_template: 'https://api.runpod.ai/v2/{endpoint_id}/v1'\n"
    )
    settings = LLMSettings.from_yaml(path)
    provider = settings.get_provider("runpod_public")
    assert (
        provider is not None and provider.endpoint_id_env == "RUNPOD_PUBLIC_ENDPOINT_ID"
    )
    assert [item.name for item in settings.get_enabled_providers()] == ["local"]
    with path.open("a") as stream:
        stream.write("    misspelled: true\n")
    settings = LLMSettings.from_yaml(path)
    with pytest.raises(ValidationError, match="misspelled"):
        settings.get_enabled_providers()
    with pytest.raises(ValidationError, match="misspelled"):
        settings.validate_providers()


@pytest.mark.parametrize(
    ("value", "error"),
    [
        ("[bad]", "routing override"),
        ("{providers: []}", "providers must be a mapping"),
        ("{providers: {minimax-anthropic: false}}", "provider .* must be a mapping"),
    ],
)
def test_bad_overlay_is_rejected(tmp_path: Path, value: str, error: str) -> None:
    config = tmp_path / "routing.yaml"
    config.write_text(f"routing: {value}\n")
    with pytest.raises(TypeError, match=error):
        load_catalogue(config, project_root=tmp_path)


def test_catalogue_rejects_ambiguous_provider_names_and_unknown_chain() -> None:
    provider = {"name": "local", "wire_format": "openai"}
    with pytest.raises(ValidationError, match="names must be unique"):
        Catalogue.model_validate(
            {"providers": [provider, provider], "fallback_chain": ["local"]}
        )
    with pytest.raises(ValidationError, match="undeclared providers"):
        Catalogue.model_validate({"providers": [provider], "fallback_chain": ["typo"]})


def test_explicit_config_wins_over_project_env_and_xdg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    project = tmp_path / "settings" / "consumer.yaml"
    project.parent.mkdir()
    project.write_text("routing: {alias_map: {selection: project}}\n")
    user_config = xdg / "consumer" / "local.yaml"
    user_config.parent.mkdir(parents=True)
    user_config.write_text("routing: {alias_map: {selection: user}}\n")
    env_config = tmp_path / "env.yaml"
    env_config.write_text("routing: {alias_map: {selection: env}}\n")
    explicit = tmp_path / "explicit.yaml"
    explicit.write_text("routing: {alias_map: {selection: explicit}}\n")
    args = {"project_name": "consumer", "project_root": tmp_path}
    assert resolve_model_id("selection", load_catalogue(**args)) == "user"
    monkeypatch.setenv("CONSUMER_CONFIG", str(env_config))
    assert resolve_model_id("selection", load_catalogue(**args)) == "env"
    assert resolve_model_id("selection", load_catalogue(explicit, **args)) == "explicit"


def test_adapter_config_resolves_case_insensitively() -> None:
    config = ProviderConfig(task_routing={"CODE_REVIEW": "Exact-Model-ID"})
    assert config.resolve_task_routing("code_review") == "Exact-Model-ID"
    assert config.get_model_for_task("Code_Review") == "Exact-Model-ID"
    assert config.resolve_task_routing("unknown") is None
