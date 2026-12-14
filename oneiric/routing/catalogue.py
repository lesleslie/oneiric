"""Packaged provider declarations and operator overrides for routing."""

import logging
from collections.abc import Mapping
from enum import StrEnum
from importlib.resources import files
from pathlib import Path
from typing import Any, Self

import yaml
from pydantic import BaseModel, Field, model_validator

from oneiric.adapters.llm.config import ProviderConfig
from oneiric.core._sources import explicit_yaml_path, yaml_layer_paths
from oneiric.deployment.config import deep_merge

logger = logging.getLogger(__name__)


class Surface(StrEnum):
    """Wire protocol a provider speaks."""

    ANTHROPIC = "anthropic"
    OPENAI = "openai"


class ProviderSpec(ProviderConfig):
    """Provider declaration with its required native wire protocol."""

    name: str = Field(min_length=1)
    wire_format: Surface
    models: dict[str, str] = Field(
        default_factory=dict,
        description="Mapping from local labels to exact upstream model IDs.",
    )


class Catalogue(BaseModel):
    """Provider declarations, model aliases, and task selection order."""

    model_config = {"extra": "forbid"}

    providers: tuple[ProviderSpec, ...]
    alias_map: dict[str, str] = Field(default_factory=dict)
    fallback_chain: tuple[str, ...]

    @model_validator(mode="after")
    def _check_provider_names(self) -> Self:
        names = {provider.name for provider in self.providers}
        if len(names) != len(self.providers):
            raise ValueError("catalogue provider names must be unique")
        unknown = set(self.fallback_chain) - names
        if unknown:
            raise ValueError(
                f"fallback_chain names undeclared providers: {sorted(unknown)}"
            )
        return self


def _read_mapping(text: str, source: str) -> dict[str, Any]:
    data = yaml.safe_load(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise TypeError(f"catalogue YAML must be a mapping: {source}")
    return data


def _catalogue_layer(data: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalize route keys before merging so mixed-case overrides work."""
    providers = data.get("providers")
    if not isinstance(providers, dict):
        raise TypeError("catalogue providers must be a mapping")
    normalized: dict[str, Any] = {}
    for name, provider in providers.items():
        if not isinstance(provider, dict):
            raise TypeError(f"catalogue provider {name!r} must be a mapping")
        task_routing = provider.get("task_routing")
        if isinstance(task_routing, dict):
            provider = {
                **provider,
                "task_routing": {
                    key.casefold(): value for key, value in task_routing.items()
                },
            }
        normalized[name] = provider
    return {**data, "providers": normalized}


def load_catalogue(
    path: str | Path | None = None,
    *,
    project_name: str = "oneiric",
    project_root: Path | None = None,
) -> Catalogue:
    """Read routing blocks in the same YAML order as Oneiric's settings loader.

    An explicit file (or ``{PROJECT_NAME}_CONFIG``) wins over XDG and project
    settings. The default project root is anchored to the installed package,
    not the worker's current directory. Mapping keys merge; lists replace.
    """
    resource = files("oneiric").joinpath("settings", "providers.yaml")
    data = _catalogue_layer(
        _read_mapping(resource.read_text(encoding="utf-8"), str(resource))
    )
    sources = [str(resource)]
    root = (
        project_root
        if project_root is not None
        else Path(__file__).resolve().parents[2]
    )
    explicit = explicit_yaml_path(path, project_name)
    layers = list(reversed(yaml_layer_paths(root, project_name)))
    if explicit is not None:
        if explicit.is_file():
            layers.append(explicit)
        else:
            logger.warning("Routing config override is missing: %s", explicit)
    for layer in layers:
        if not layer.is_file():
            continue
        settings = _read_mapping(layer.read_text(encoding="utf-8"), str(layer))
        if "routing" not in settings:
            continue
        override = settings["routing"]
        if not isinstance(override, dict):
            raise TypeError(f"routing override must be a mapping: {layer}")
        data = deep_merge(data, _catalogue_layer({"providers": {}, **override}))
        sources.append(str(layer))
    providers = [
        {**provider, "name": name} for name, provider in data["providers"].items()
    ]
    catalogue = Catalogue.model_validate({**data, "providers": providers})
    logger.info(
        "Loaded routing catalogue (%s): providers=%d fallback_chain=%s",
        sources,
        len(catalogue.providers),
        catalogue.fallback_chain,
    )
    return catalogue
