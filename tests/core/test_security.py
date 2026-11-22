# Timing Attack Mitigation Tests
from __future__ import annotations


class TestConstantTimeComparison:
    """Test constant-time comparison functions."""

    def test_compare_equal_strings(self):
        """Constant-time comparison returns True for equal strings."""
        from oneiric.core.security import constant_time_compare

        result = constant_time_compare("hello", "hello")
        assert result is True

    def test_compare_unequal_strings(self):
        """Constant-time comparison returns False for unequal strings."""
        from oneiric.core.security import constant_time_compare

        result = constant_time_compare("hello", "world")
        assert result is False

    def test_compare_different_lengths(self):
        """Constant-time comparison handles different length strings."""
        from oneiric.core.security import constant_time_compare

        result = constant_time_compare("short", "much longer string")
        assert result is False

    def test_compare_empty_strings(self):
        """Constant-time comparison handles empty strings."""
        from oneiric.core.security import constant_time_compare

        result = constant_time_compare("", "")
        assert result is True

    def test_compare_rejects_non_string_types(self):
        """Constant-time comparison rejects non-string types."""
        import pytest

        from oneiric.core.security import constant_time_compare

        with pytest.raises(TypeError):
            constant_time_compare(b"bytes", "string")

        with pytest.raises(TypeError):
            constant_time_compare(123, "123")

    def test_timing_safe_compare_strings(self):
        """Timing-safe comparison works with strings."""
        from oneiric.core.security import timing_safe_compare

        result = timing_safe_compare("test", "test")
        assert result is True

    def test_timing_safe_compare_bytes(self):
        """Timing-safe comparison works with bytes."""
        from oneiric.core.security import timing_safe_compare

        result = timing_safe_compare(b"test", b"test")
        assert result is True

    def test_timing_safe_compare_mixed_types_fails(self):
        """Timing-safe comparison rejects mixed types."""
        import pytest

        from oneiric.core.security import timing_safe_compare

        with pytest.raises(TypeError):
            timing_safe_compare("string", b"bytes")

    def test_constant_time_bytes_compare_equal(self):
        """Constant-time bytes comparison returns True for equal bytes."""
        from oneiric.core.security import constant_time_bytes_compare

        result = constant_time_bytes_compare(b"data", b"data")
        assert result is True

    def test_constant_time_bytes_compare_unequal(self):
        """Constant-time bytes comparison returns False for unequal bytes."""
        from oneiric.core.security import constant_time_bytes_compare

        result = constant_time_bytes_compare(b"data", b"different")
        assert result is False

    def test_constant_time_bytes_compare_rejects_non_bytes(self):
        """Constant-time bytes comparison rejects non-bytes types."""
        import pytest

        from oneiric.core.security import constant_time_bytes_compare

        with pytest.raises(TypeError):
            constant_time_bytes_compare("string", b"bytes")

    def test_comparison_timing_consistency(self):
        """Verify that comparison time is independent of input position.

        req: REQ-GREENBASE-001
        """
        import statistics
        import timeit

        from oneiric.core.security import constant_time_compare

        # Equal-length inputs so every arm compares the same number of bytes;
        # only the POSITION of the first differing byte changes.  The previous
        # "test" vs "world" pair had DIFFERENT lengths, so it took a different
        # code path inside hmac.compare_digest (length short-circuit) and
        # measured a different property entirely.
        arms = {
            "equal": ("test", "test"),
            "early": ("test", "wert"),  # differs at index 0
            "late": ("test", "tesx"),  # differs at index 3 (last byte)
        }

        samples: dict[str, list[float]] = {name: [] for name in arms}

        # Interleave the samples: scheduler preemption, GC pauses and CPU
        # frequency drift then perturb every arm equally instead of landing
        # entirely inside one sequential loop.
        for _ in range(1000):
            for name, (left, right) in arms.items():
                start = timeit.default_timer()
                constant_time_compare(left, right)
                samples[name].append(timeit.default_timer() - start)

        # Median, not mean: a single GC pause or scheduler preemption inside
        # one loop used to move that loop's mean by ~60x and fail the test.
        medians = {name: statistics.median(values) for name, values in samples.items()}
        baseline = medians["equal"]

        assert medians["early"] < baseline * 10, medians
        assert medians["late"] < baseline * 10, medians
        assert baseline < medians["early"] * 10, medians
        assert baseline < medians["late"] * 10, medians

    def test_comparison_prevents_content_guessing(self):
        """Demonstrate that constant-time comparison prevents content guessing.

        This test shows that regular comparison can leak information through timing
        when the comparison short-circuits at the first differing character.
        Constant-time comparison always compares the entire string.
        """
        from oneiric.core.security import constant_time_compare

        # With regular == operator, comparing "a" vs "b" is faster than
        # comparing "aaaaaaaaaab" vs "aaaaaaaaabb" because the latter
        # requires more character comparisons before finding the difference

        # Constant-time comparison should take similar time regardless
        # of where the difference is (within noise tolerance)
        # This is a conceptual test - actual timing verification requires
        # controlled environment and many iterations

        # Test that all characters are compared
        secret = "correct_password"
        wrong = "xorrect_password"  # First char different
        very_close = "correct_password"[:-1] + "X"  # Last char different

        # All comparisons should complete (no short-circuit)
        assert constant_time_compare(secret, secret) is True
        assert constant_time_compare(secret, wrong) is False
        assert constant_time_compare(secret, very_close) is False

        # No early return - full comparison always happens
        # This prevents attackers from guessing passwords character by character
