from __future__ import annotations

from types import SimpleNamespace

import pytest

from oneiric.routing import Catalogue, tier_selector
from oneiric.routing.classifier import Tier, TierDecision


class StubClassifier:
    def __init__(self, tier: Tier) -> None:
        self.tier = tier
        self.prompts: list[str] = []

    async def classify(self, prompt: str) -> TierDecision:
        self.prompts.append(prompt)
        return TierDecision(self.tier, 0.9, "keyword")


def _catalogue(*, simple_route: bool = True) -> Catalogue:
    task_routing = {"SIMPLE": "MiniMax-M3.1-Flash"} if simple_route else {}
    return Catalogue.model_validate(
        {
            "providers": [
                {
                    "name": "minimax-anthropic",
                    "wire_format": "anthropic",
                    "models": {"fast": "MiniMax-M3.1-Flash"},
                    "task_routing": task_routing,
                }
            ],
            "fallback_chain": ("minimax-anthropic",),
        }
    )


@pytest.mark.parametrize("tier", [Tier.MEDIUM, Tier.COMPLEX])
async def test_selector_never_overrides_the_callers_model(tier: Tier) -> None:
    selector = tier_selector(_catalogue(), StubClassifier(tier))
    ctx = SimpleNamespace(model="MiniMax-M4", prompt="refactor this module")
    assert await selector(ctx) == "MiniMax-M4"


async def test_selector_downgrades_only_a_simple_request() -> None:
    selector = tier_selector(_catalogue(), StubClassifier(Tier.SIMPLE))
    ctx = SimpleNamespace(model="MiniMax-M4", prompt="add a docstring")
    assert await selector(ctx) == "MiniMax-M3.1-Flash"


async def test_selector_without_a_simple_route_keeps_the_caller_model() -> None:
    selector = tier_selector(
        _catalogue(simple_route=False), StubClassifier(Tier.SIMPLE)
    )
    ctx = SimpleNamespace(model="MiniMax-M4", prompt="add a docstring")
    assert await selector(ctx) == "MiniMax-M4"


async def test_selector_reads_structured_prompt_parts() -> None:
    classifier = StubClassifier(Tier.SIMPLE)
    selector = tier_selector(_catalogue(), classifier)
    ctx = SimpleNamespace(
        model="MiniMax-M4",
        prompt=[SimpleNamespace(content="add a docstring")],
    )
    assert await selector(ctx) == "MiniMax-M3.1-Flash"
    assert classifier.prompts == ["add a docstring"]


async def test_selector_skips_classification_for_an_empty_prompt() -> None:
    classifier = StubClassifier(Tier.SIMPLE)
    selector = tier_selector(_catalogue(), classifier)
    ctx = SimpleNamespace(model="MiniMax-M4", prompt="")
    assert await selector(ctx) == "MiniMax-M4"
    assert classifier.prompts == []
