"""Downward-only tier model selection for Pydantic AI's SelectModel capability."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .classifier import Tier, TierClassifier
from .resolver import resolve_task_model

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from .catalogue import Catalogue

ModelSelection = Any


def _prompt_text(ctx: Any) -> str:
    prompt = getattr(ctx, "prompt", None)
    if isinstance(prompt, str):
        return prompt
    if prompt is None:
        return ""
    parts: list[str] = []
    for part in prompt:
        if isinstance(part, str):
            parts.append(part)
        else:
            content = getattr(part, "content", None)
            if isinstance(content, str):
                parts.append(content)
    return "\n".join(parts)


def tier_selector(
    catalogue: Catalogue, classifier: TierClassifier
) -> Callable[[Any], Awaitable[ModelSelection]]:
    """Return a selector that downgrades SIMPLE prompts and never upgrades."""
    concise_model = resolve_task_model("simple", catalogue)

    async def select(ctx: Any) -> ModelSelection:
        prompt = _prompt_text(ctx)
        if not prompt.strip():
            return ctx.model
        decision = await classifier.classify(prompt)
        if decision.tier is Tier.SIMPLE and concise_model is not None:
            return concise_model
        return ctx.model

    return select
