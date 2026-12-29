"""Tests for the shared per-category relevance half-life table.

Pins the fleet contract owned by Oneiric (Phase 3 of
``mahavishnu/docs/plans/2026-11-20-fleet-memory-retrieval-quality.md``):

- sessions 5 days, decisions 90 days, preferences 365 days;
- factor is ``0.5 ** (age / half_life)`` — exactly one half-life old is
  ``0.5x``;
- every computed decay carries the half-life id and the factor so returned
  rows are explainable;
- the factor is ranking-only: a very old record still yields a factor and
  nothing in the module removes records.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from datetime import timedelta
from typing import cast

import pytest

from oneiric.core.relevance_decay import (
    HALF_LIFE_TABLE,
    HALF_LIFE_TABLE_VERSION,
    HalfLife,
    RelevanceDecay,
    get_half_life,
    relevance_decay,
)

_EXPECTED_DAYS = {
    "sessions": 5,
    "decisions": 90,
    "preferences": 365,
}

_EXPECTED_IDS = {
    "sessions": "sessions-5d",
    "decisions": "decisions-90d",
    "preferences": "preferences-365d",
}


class TestHalfLifeTable:
    def test_table_holds_the_fleet_categories_and_values(self) -> None:
        assert set(HALF_LIFE_TABLE) == set(_EXPECTED_DAYS)
        for category, days in _EXPECTED_DAYS.items():
            entry = HALF_LIFE_TABLE[category]
            assert entry.half_life == timedelta(days=days)
            assert entry.half_life_id == _EXPECTED_IDS[category]
            assert entry.rationale.strip()

    def test_table_ids_are_unique(self) -> None:
        ids = [entry.half_life_id for entry in HALF_LIFE_TABLE.values()]
        assert len(ids) == len(set(ids))

    def test_table_is_read_only(self) -> None:
        mutable = cast("MutableMapping[str, HalfLife]", HALF_LIFE_TABLE)
        with pytest.raises(TypeError):
            mutable["sessions"] = HalfLife(
                half_life_id="x",
                half_life=timedelta(days=1),
                rationale="mutated",
            )

    def test_table_version_is_published(self) -> None:
        assert HALF_LIFE_TABLE_VERSION == "1"

    def test_half_life_rejects_non_positive_duration(self) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            HalfLife(
                half_life_id="sessions-0d",
                half_life=timedelta(0),
                rationale="invalid",
            )


class TestRelevanceDecay:
    def test_fresh_record_scores_one(self) -> None:
        for category in _EXPECTED_DAYS:
            assert relevance_decay(category, timedelta(0)).decay_factor == 1.0

    @pytest.mark.parametrize(
        ("category", "half_life"),
        [
            ("sessions", timedelta(days=5)),
            ("decisions", timedelta(days=90)),
            ("preferences", timedelta(days=365)),
        ],
    )
    def test_one_half_life_halves_the_factor(
        self, category: str, half_life: timedelta
    ) -> None:
        result = relevance_decay(category, half_life)

        assert result.decay_factor == pytest.approx(0.5)
        assert result.decay_policy_id == _EXPECTED_IDS[category]

    def test_two_half_lives_quarter_the_factor(self) -> None:
        sessions = get_half_life("sessions")
        assert sessions is not None
        result = relevance_decay("sessions", sessions.half_life * 2)
        assert result.decay_factor == pytest.approx(0.25)

    def test_factor_follows_the_half_life_formula(self) -> None:
        age = timedelta(days=17, hours=3)
        expected = 0.5 ** (age / timedelta(days=90))
        assert relevance_decay("decisions", age).decay_factor == pytest.approx(expected)

    def test_result_records_id_and_factor(self) -> None:
        result = relevance_decay("preferences", timedelta(days=30))
        assert isinstance(result, RelevanceDecay)
        assert result.decay_policy_id == "preferences-365d"
        assert 0.0 < result.decay_factor < 1.0

    def test_negative_age_clamps_to_fresh(self) -> None:
        result = relevance_decay("sessions", timedelta(days=-3))
        assert result.decay_factor == 1.0

    def test_very_old_record_still_returns_a_factor(self) -> None:
        # Ranking only: decay never deletes or hides a record, so an aged
        # record still resolves to a factor and its policy id.
        result = relevance_decay("sessions", timedelta(days=50))
        assert result.decay_factor > 0.0
        assert result.decay_policy_id == "sessions-5d"

    def test_unknown_category_raises_with_known_categories(self) -> None:
        with pytest.raises(KeyError, match="sessions"):
            relevance_decay("handoffs", timedelta(days=1))

    def test_get_half_life_returns_none_for_unknown_category(self) -> None:
        assert get_half_life("handoffs") is None
        assert get_half_life("decisions") is HALF_LIFE_TABLE["decisions"]
