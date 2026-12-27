"""Model id resolution through the catalogue's single alias map.

The router asks the catalogue which upstream model id a request means.
The catalogue answers with the id the upstream expects when it knows the
alias, and with the id it was given when it does not -- an unknown model
is not a routing failure, it is a model the fleet may still host.
"""

from __future__ import annotations

from oneiric.routing import Catalogue, ProviderSpec, Surface, resolve_model_id


def _catalogue() -> Catalogue:
    """A one-provider catalogue carrying a single alias."""
    return Catalogue.model_validate(
        {
            "providers": [
                {
                    "name": "minimax-anthropic",
                    "wire_format": "anthropic",
                    "models": {"fast": "MiniMax-M3.1-Flash"},
                    "task_routing": {"SIMPLE": "MiniMax-M3.1-Flash"},
                }
            ],
            "alias_map": {"claude-haiku-5-5": "MiniMax-M3.1-Flash"},
            "fallback_chain": ("minimax-anthropic",),
        }
    )


def test_unknown_model_id_passes_through_unchanged() -> None:
    """A model the catalogue never heard of must not 404."""
    assert (
        resolve_model_id("some-model-we-do-not-host", _catalogue())
        == "some-model-we-do-not-host"
    )


def test_known_alias_resolves_to_the_upstream_model_id() -> None:
    """A known alias answers with the id the upstream expects."""
    assert resolve_model_id("claude-haiku-5-5", _catalogue()) == "MiniMax-M3.1-Flash"


def test_catalogue_holds_providers_alias_map_and_fallback_chain() -> None:
    """The catalogue keeps the three things the router resolves against."""
    catalogue = _catalogue()

    assert [provider.name for provider in catalogue.providers] == ["minimax-anthropic"]
    assert catalogue.alias_map == {"claude-haiku-5-5": "MiniMax-M3.1-Flash"}
    assert catalogue.fallback_chain == ("minimax-anthropic",)


def test_provider_spec_carries_its_wire_format_and_models() -> None:
    """A provider declares the protocol it speaks and the models it serves."""
    provider = ProviderSpec.model_validate(
        {
            "name": "minimax-openai",
            "wire_format": "openai",
            "models": {"balanced": "DeepSeek-Flash"},
        }
    )

    assert provider.wire_format is Surface.OPENAI
    assert provider.models == {"balanced": "DeepSeek-Flash"}


def test_surface_names_the_two_protocols() -> None:
    """The two upstreams are not interchangeable, so the surface is explicit."""
    assert Surface.ANTHROPIC == "anthropic"
    assert Surface.OPENAI == "openai"
