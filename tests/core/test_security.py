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


class TestSplitImportPath:
    """split_import_path() understands both import spellings."""

    def test_splits_dotted_path(self):
        """A dotted path splits into its module and attribute."""
        from oneiric.core.security import split_import_path

        assert split_import_path("oneiric.core.config.AppConfig") == (
            "oneiric.core.config",
            "AppConfig",
        )

    def test_splits_colon_path(self):
        """A colon path splits into its module and attribute."""
        from oneiric.core.security import split_import_path

        assert split_import_path("oneiric.core.config:AppConfig") == (
            "oneiric.core.config",
            "AppConfig",
        )

    def test_missing_attribute_yields_empty_parts(self):
        """A path with no attribute yields an empty attribute."""
        from oneiric.core.security import split_import_path

        assert split_import_path("oneiric.core.config.") == (
            "oneiric.core.config",
            "",
        )


class TestValidateSettingsModelPath:
    """validate_settings_model_path() guards the settings-model import."""

    def test_accepts_dotted_path_on_the_allowlist(self):
        """A dotted path on the allowlist validates."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("oneiric.core.config.AppConfig")

        assert is_valid is True
        assert error is None

    def test_accepts_colon_path_on_the_allowlist(self):
        """A colon path on the allowlist validates."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("oneiric.core.config:AppConfig")

        assert is_valid is True
        assert error is None

    def test_rejects_malformed_path(self):
        """A path with no module or attribute is rejected."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("AppConfig")

        assert is_valid is False
        assert error is not None

    def test_rejects_path_with_an_illegal_character(self):
        """A path whose attribute is not an identifier is rejected."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("oneiric.core.config.App-Config")

        assert is_valid is False
        assert error is not None

    def test_rejects_blocked_module(self):
        """A blocked module is rejected."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("subprocess.Popen")

        assert is_valid is False
        assert error is not None
        assert "blocked" in error

    def test_rejects_module_outside_the_allowlist(self):
        """A module outside the allowlist is rejected."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path("evil.module.Model")

        assert is_valid is False
        assert error is not None
        assert "allowlist" in error

    def test_rejects_empty_allowlist(self):
        """An empty allowlist refuses every path."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path(
            "oneiric.core.config.AppConfig", allowed_prefixes=[]
        )

        assert is_valid is False
        assert error is not None
        assert "allowlist" in error


class TestAllowlistIsAnchoredAtAModuleBoundary:
    """A prefix names a namespace, not a string prefix.

    The comparison used to be a bare ``module_path.startswith(prefix)``,
    which is not anchored: the prefix "oneiric" also matches
    "oneiric_evil". The prefix is operator-supplied text and the module
    path can come from a remote manifest, so the comparison is the thing
    that decides whether an arbitrary module may be imported.
    """

    def test_a_sibling_package_name_is_refused(self):
        """A module whose name merely starts with the prefix is refused."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path(
            "oneiric_evil.module.Model", allowed_prefixes=["oneiric"]
        )

        assert is_valid is False
        assert error is not None
        assert "allowlist" in error

    def test_a_prefix_without_a_trailing_dot_still_admits_its_namespace(self):
        """A dot-less prefix means the same namespace as a dotted one."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path(
            "oneiric.core.config.AppConfig", allowed_prefixes=["oneiric"]
        )

        assert is_valid is True
        assert error is None

    def test_an_empty_prefix_admits_nothing(self):
        """An empty prefix is refused rather than matching everything."""
        from oneiric.core.security import validate_settings_model_path

        is_valid, error = validate_settings_model_path(
            "oneiric.core.config.AppConfig", allowed_prefixes=[""]
        )

        assert is_valid is False
        assert error is not None
        assert "allowlist" in error

    def test_a_sibling_package_name_is_refused_for_a_factory(self):
        """The factory import carries the same guard, and the same fix."""
        from oneiric.core.security import validate_factory_string

        is_valid, error = validate_factory_string(
            "oneiric_evil.module:hack", allowed_prefixes=["oneiric"]
        )

        assert is_valid is False
        assert error is not None
        assert "allowlist" in error

    def test_the_default_allowlist_still_admits_the_package(self):
        """The shipped default is unaffected by the anchoring."""
        from oneiric.core.security import validate_factory_string

        is_valid, error = validate_factory_string("oneiric.core.config:build")

        assert is_valid is True
        assert error is None
