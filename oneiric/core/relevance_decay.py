"""Shared per-category relevance half-life table for fleet memory retrieval.

Oneiric owns the table so Akosha (derived records) and Bodai Kit
(operator-continuity records) apply one shared policy instead of forking it
per component (ADR 020 §1).

This is a **ranking** factor, not a retention policy. The score factor is::

    0.5 ** (age / half_life)

It multiplies a record's score **after** fusion and **before** any
importance weighting — the order changes results, so consumers must keep
that ordering. Decay only scales ranking scores; it never deletes, expires,
or hides a record anywhere. Correction and deletion stay with the semantic
owner (ADR 020 §8), and a retention policy remains a separate, explicit
decision.

Categories and half-lives (Kit's published values are the reference):

===========  ==========  ==============================================
Category     Half-life   Rationale
===========  ==========  ==============================================
sessions     5 days      a transcript's value decays within a week
decisions    90 days     a decision holds until it is superseded
preferences  365 days    a preference is durable until corrected
===========  ==========  ==============================================

Consumers record ``decay_policy_id`` and ``decay_factor`` from
:func:`relevance_decay` on every returned row, so a score is explainable
after the fact.

Public API::

    from oneiric.core.relevance_decay import (
        HALF_LIFE_TABLE,
        HALF_LIFE_TABLE_VERSION,
        HalfLife,
        RelevanceDecay,
        get_half_life,
        relevance_decay,
    )
"""

# req: REQ-FLEETMEM-003

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType

__all__ = [
    "HALF_LIFE_TABLE",
    "HALF_LIFE_TABLE_VERSION",
    "HalfLife",
    "RelevanceDecay",
    "get_half_life",
    "relevance_decay",
]

#: Version of the shared half-life table, reported by recall-decay health
#: feeds. Bump it when an entry's half-life or id changes.
HALF_LIFE_TABLE_VERSION: str = "1"

_ZERO_AGE = timedelta(0)


@dataclass(frozen=True, slots=True)
class HalfLife:
    """One category's entry in the shared relevance half-life table.

    ``half_life_id`` is the stable identifier recorded as
    ``decay_policy_id`` on scored rows; it changes when the half-life does,
    so a row's id names the exact parameter that produced its factor.
    """

    half_life_id: str
    half_life: timedelta
    rationale: str

    def __post_init__(self) -> None:
        if self.half_life <= _ZERO_AGE:
            raise ValueError(
                f"half-life for {self.half_life_id!r} must be positive; "
                f"got {self.half_life!r}"
            )


@dataclass(frozen=True, slots=True)
class RelevanceDecay:
    """Ranking decay computed for one record: policy id and score factor."""

    decay_policy_id: str
    decay_factor: float


#: Category -> half-life. Per-category ranking only; never a retention rule.
HALF_LIFE_TABLE: Mapping[str, HalfLife] = MappingProxyType(
    {
        "sessions": HalfLife(
            half_life_id="sessions-5d",
            half_life=timedelta(days=5),
            rationale="a transcript's value decays within a week",
        ),
        "decisions": HalfLife(
            half_life_id="decisions-90d",
            half_life=timedelta(days=90),
            rationale="a decision holds until it is superseded",
        ),
        "preferences": HalfLife(
            half_life_id="preferences-365d",
            half_life=timedelta(days=365),
            rationale="a preference is durable until corrected",
        ),
    }
)


def get_half_life(category: str) -> HalfLife | None:
    """Return the shared half-life entry for ``category``, else ``None``."""
    return HALF_LIFE_TABLE.get(category)


def relevance_decay(category: str, age: timedelta) -> RelevanceDecay:
    """Compute the ranking relevance decay for one record.

    The score factor is ``0.5 ** (age / half_life)``. Consumers apply it to
    a record's score **after** fusion and **before** importance weighting;
    the factor only ranks records and never deletes or expires them.

    ``age`` is the time since the record was created or last confirmed. A
    negative age (clock skew) clamps to zero so the factor never exceeds
    ``1.0``.

    Raises:
        KeyError: ``category`` has no entry in :data:`HALF_LIFE_TABLE`.
    """
    entry = get_half_life(category)
    if entry is None:
        known = ", ".join(sorted(HALF_LIFE_TABLE))
        raise KeyError(
            f"no relevance half-life for category {category!r}; known: {known}"
        )
    effective_age = max(_ZERO_AGE, age)
    return RelevanceDecay(
        decay_policy_id=entry.half_life_id,
        decay_factor=0.5 ** (effective_age / entry.half_life),
    )
