from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from oneiric.routing._keywords import (
    ALL_KEYWORDS,
    COMPLEX_KEYWORDS,
    MEDIUM_KEYWORDS,
    SIMPLE_KEYWORDS,
)
from oneiric.routing.classifier import (
    JevClassifier,
    KeywordClassifier,
    Tier,
    TierDecision,
    classify_tier,
)


class RaisingClassifier:
    async def classify(self, prompt: str) -> TierDecision:
        raise RuntimeError("jev is unavailable")


class StubAgent:
    async def run(self, prompt: str, *, timeout: float) -> Any:
        assert prompt == "classify this"
        assert timeout == 1.5
        return SimpleNamespace(
            output="MEDIUM",
            response=SimpleNamespace(
                provider_details={"confidence": {"response": 0.81}}
            ),
        )


def test_keyword_table_keeps_all_198_phrases() -> None:
    assert len(COMPLEX_KEYWORDS) == 64
    assert len(MEDIUM_KEYWORDS) == 66
    assert len(SIMPLE_KEYWORDS) == 68
    assert len(ALL_KEYWORDS) == 198


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("add a docstring to this function.", Tier.SIMPLE),
        (
            "act as a copy editor on these headlines and justify each change.",
            Tier.MEDIUM,
        ),
        (
            (
                "`authz` decisions are cached in three regions; how do we invalidate "
                "when one is offline?"
            ),
            Tier.COMPLEX,
        ),
    ],
)
async def test_keyword_classifier_matches_preserved_phrases(
    prompt: str, expected: Tier
) -> None:
    decision = await KeywordClassifier().classify(prompt)
    assert decision.tier is expected
    assert decision.source == "keyword"
    assert decision.confidence > 0


async def test_keyword_classifier_is_safe_for_an_unmatched_prompt() -> None:
    decision = await KeywordClassifier().classify("tidy the thing up")
    assert decision == TierDecision(Tier.MEDIUM, 0.0, "keyword")


async def test_classifier_falls_back_to_keyword_when_jev_errors() -> None:
    decision = await classify_tier(
        "add a docstring to this function.", RaisingClassifier()
    )
    assert decision.source == "keyword"
    assert decision.tier is Tier.SIMPLE


async def test_jev_classifier_reads_confidence_from_the_response() -> None:
    decision = await JevClassifier(agent=StubAgent()).classify("classify this")
    assert decision == TierDecision(Tier.MEDIUM, 0.81, "jev")
