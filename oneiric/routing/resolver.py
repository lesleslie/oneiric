"""Deterministic catalogue lookups; no provider clients or network calls."""

import os
import re
from urllib.parse import urlsplit

from pydantic import SecretStr

from oneiric.adapters.llm._security import validate_base_url

from .catalogue import Catalogue, ProviderSpec, Surface


def resolve_model_id(model_id: str, catalogue: Catalogue) -> str:
    """Resolve a catalogue alias once; pass unknown IDs through unchanged."""
    return catalogue.alias_map.get(model_id, model_id)


def resolve_task_model(task: str, catalogue: Catalogue) -> str | None:
    """Return the first enabled provider's matching route in fallback order."""
    providers = {
        provider.name: provider for provider in catalogue.providers if provider.enabled
    }
    for name in catalogue.fallback_chain:
        provider = providers.get(name)
        if provider is not None and (model := provider.resolve_task_routing(task)):
            return resolve_model_id(model, catalogue)
    return None


def _connection_url(provider: ProviderSpec) -> str | None:
    template = provider.base_url_template
    if template is not None:
        endpoint_id = os.environ.get(provider.endpoint_id_env or "", "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", endpoint_id):
            return None
        # Endpoint IDs belong in a path segment, never in the URL authority.
        if "{endpoint_id}" not in urlsplit(template).path.split("/"):
            raise ValueError(
                "provider endpoint URL template must contain an endpoint_id path segment"
            )
        base_url = template.replace("{endpoint_id}", endpoint_id, 1)
        if base_url == template or any(char in base_url for char in "{}"):
            raise ValueError("invalid provider endpoint URL template")
    else:
        base_url = provider.base_url
    if not base_url or base_url.startswith("${"):
        return None
    return validate_base_url(base_url)


def _connectable(provider: ProviderSpec) -> ProviderSpec | None:
    api_key = provider.api_key.get_secret_value()
    if (not api_key.strip() or api_key.startswith("${")) and provider.api_key_env:
        api_key = os.environ.get(provider.api_key_env, "")
    if provider.require_auth and (not api_key.strip() or api_key.startswith("${")):
        return None
    base_url = _connection_url(provider)
    if base_url is None:
        return None
    return provider.model_copy(
        update={"api_key": SecretStr(api_key), "base_url": base_url}
    )


def resolve_provider(
    model_id: str, surface: Surface, catalogue: Catalogue
) -> ProviderSpec:
    """Resolve an enabled, configured provider for the protocol, or raise LookupError.

    Prefer fallback-chain order; ties outside the chain follow declaration order.
    Never silently switch protocols or treat a known model alias as a usable route.
    """
    model = resolve_model_id(model_id, catalogue)
    providers = {provider.name: provider for provider in catalogue.providers}
    order = dict.fromkeys((*catalogue.fallback_chain, *providers))
    for name in order:
        provider = providers[name]
        if (
            provider.enabled
            and provider.wire_format == surface
            and model in provider.models.values()
        ):
            resolved = _connectable(provider)
            if resolved is not None:
                return resolved
    raise LookupError(f"no configured {surface.value} provider for model {model!r}")
