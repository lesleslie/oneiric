"""Request-tier classification with Jev and the preserved keyword fallback."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from ._keywords import COMPLEX_KEYWORDS, MEDIUM_KEYWORDS, SIMPLE_KEYWORDS

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)


class Tier(StrEnum):
    """Complexity tier returned by the classifier."""

    SIMPLE = "SIMPLE"
    MEDIUM = "MEDIUM"
    COMPLEX = "COMPLEX"


@dataclass(frozen=True)
class TierDecision:
    """One classification result and the path that produced it."""

    tier: Tier
    confidence: float
    source: Literal["jev", "keyword"]


@runtime_checkable
class TierClassifier(Protocol):
    """Classifier contract shared by Jev and the keyword fallback."""

    async def classify(self, prompt: str) -> TierDecision: ...


_PRIORITY = {Tier.SIMPLE: 0, Tier.MEDIUM: 1, Tier.COMPLEX: 2}
_TRANSLATION = str.maketrans("", "", "`'\".,!?;:()[]{}")


def _normalise(text: str) -> str:
    return " ".join(text.casefold().translate(_TRANSLATION).split())


class KeywordClassifier:
    """Deterministic classifier over the fleet's 198-phrase fallback table."""

    def __init__(
        self,
        *,
        simple_keywords: Sequence[str] = SIMPLE_KEYWORDS,
        medium_keywords: Sequence[str] = MEDIUM_KEYWORDS,
        complex_keywords: Sequence[str] = COMPLEX_KEYWORDS,
    ) -> None:
        self._keywords = {
            Tier.SIMPLE: tuple(_normalise(word) for word in simple_keywords),
            Tier.MEDIUM: tuple(_normalise(word) for word in medium_keywords),
            Tier.COMPLEX: tuple(_normalise(word) for word in complex_keywords),
        }

    async def classify(self, prompt: str) -> TierDecision:
        """Return the highest-scoring tier, preferring the safer tier on ties."""
        text = _normalise(prompt)
        counts = {
            tier: sum(1 for phrase in phrases if phrase and phrase in text)
            for tier, phrases in self._keywords.items()
        }
        top_score = max(counts.values(), default=0)
        if top_score == 0:
            return TierDecision(tier=Tier.MEDIUM, confidence=0.0, source="keyword")
        top_tier = max(
            (tier for tier, score in counts.items() if score == top_score),
            key=lambda tier: _PRIORITY[tier],
        )
        total = sum(counts.values())
        return TierDecision(
            tier=top_tier,
            confidence=top_score / total,
            source="keyword",
        )


class JevClassifier:
    """Decision-model classifier using TypeSafe's Jev over the Decisions protocol."""

    def __init__(
        self,
        *,
        agent: Any = None,
        model: Any = None,
        timeout: float = 1.5,
        boolean_threshold: float = 0.5,
        route_threshold: float = 0.5,
    ) -> None:
        self._agent = agent
        self._model = model
        self._timeout = timeout
        self._boolean_threshold = boolean_threshold
        self._route_threshold = route_threshold

    def _build_agent(self) -> Any:
        from pydantic_ai import Agent
        from pydantic_ai.models.decision import DecisionModelSettings
        from pydantic_ai.models.typesafe import TypeSafeModel

        model = self._model
        if model is None:
            model = TypeSafeModel("jev-latest", provider="typesafe")
        settings = DecisionModelSettings(
            decision_boolean_threshold=self._boolean_threshold,
            decision_route_threshold=self._route_threshold,
        )
        return Agent(
            model,
            output_type=Literal["SIMPLE", "MEDIUM", "COMPLEX"],
            model_settings=settings,
        )

    async def classify(self, prompt: str) -> TierDecision:
        """Ask Jev for a tier and read its confidence from the model response."""
        if self._agent is None:
            self._agent = self._build_agent()
        result = await self._agent.run(prompt, timeout=self._timeout)
        tier = Tier(getattr(result, "output", None))
        response = getattr(result, "response", None)
        details = getattr(response, "provider_details", None) or {}
        confidence = 0.0
        if isinstance(details, Mapping):
            confidences = details.get("confidence")
            if isinstance(confidences, Mapping):
                value = confidences.get("response")
                if isinstance(value, int | float):
                    confidence = float(value)
        return TierDecision(tier=tier, confidence=confidence, source="jev")


async def classify_tier(
    prompt: str,
    classifier: TierClassifier | None = None,
    *,
    fallback: TierClassifier | None = None,
) -> TierDecision:
    """Classify through the decision model, falling back to keywords on any error."""
    primary = JevClassifier() if classifier is None else classifier
    try:
        return await primary.classify(prompt)
    except Exception:
        logger.warning(
            "Tier classification failed; using keyword fallback", exc_info=True
        )
        keyword = KeywordClassifier() if fallback is None else fallback
        return await keyword.classify(prompt)
