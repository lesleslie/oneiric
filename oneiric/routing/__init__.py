"""Public model-routing catalogue and lookup API."""

from .catalogue import Catalogue, ProviderSpec, Surface, load_catalogue
from .chain import provider_chain
from .classifier import (
    JevClassifier,
    KeywordClassifier,
    Tier,
    TierClassifier,
    TierDecision,
    classify_tier,
)
from .resolver import resolve_model_id, resolve_provider, resolve_task_model
from .selector import tier_selector

__all__ = [
    "Catalogue",
    "JevClassifier",
    "KeywordClassifier",
    "ProviderSpec",
    "Surface",
    "Tier",
    "TierClassifier",
    "TierDecision",
    "classify_tier",
    "load_catalogue",
    "provider_chain",
    "resolve_model_id",
    "resolve_provider",
    "resolve_task_model",
    "tier_selector",
]
