"""Unit tests for parameter space module.

Tests for ParameterRange, ParameterSpace, and parameter generation/validation.
Target coverage: ≥85%
"""

import pytest

from src.optimization.parameter_space import ParameterRange, ParameterSpace


class TestParameterRange:
    """Test ParameterRange validation and value generation."""

    def test_parameter_range_valid_initialization(self):
        """Test valid ParameterRange creation."""
        pr = ParameterRange(
            name="lookback_period",
            min_value=20.0,
            max_value=200.0,
            step=5.0,
            current_value=50.0,
        )
        assert pr.name == "lookback_period"
        assert pr.min_value == 20.0
        assert pr.max_value == 200.0
        assert pr.step == 5.0
        assert pr.current_value == 50.0

    def test_parameter_range_invalid_min_max(self):
        """Test ParameterRange rejects min >= max."""
        with pytest.raises(ValueError, match="min_value.*must be < max_value"):
            ParameterRange(
                name="test",
                min_value=100.0,
                max_value=50.0,
                step=5.0,
                current_value=75.0,
            )

    def test_parameter_range_invalid_step(self):
        """Test ParameterRange rejects non-positive step."""
        with pytest.raises(ValueError, match="step must be positive"):
            ParameterRange(
                name="test",
                min_value=1.0,
                max_value=10.0,
                step=0.0,
                current_value=5.0,
            )

    def test_parameter_range_current_value_out_of_range(self):
        """Test ParameterRange rejects current_value outside range."""
        with pytest.raises(ValueError, match="current_value.*not in range"):
            ParameterRange(
                name="test",
                min_value=1.0,
                max_value=10.0,
                step=1.0,
                current_value=15.0,
            )

    def test_parameter_range_generate_values(self):
        """Test value generation from ParameterRange."""
        pr = ParameterRange(
            name="zscore_entry",
            min_value=1.0,
            max_value=4.0,
            step=0.5,
            current_value=2.0,
        )
        values = pr.generate_values()
        assert len(values) > 0
        assert values[0] == pytest.approx(1.0)
        assert values[-1] == pytest.approx(4.0)
        # Check that all values are within range
        for v in values:
            assert 1.0 <= v <= 4.0

    def test_parameter_range_generate_values_single_step(self):
        """Test value generation with minimal range."""
        pr = ParameterRange(
            name="test",
            min_value=5.0,
            max_value=6.0,
            step=1.0,
            current_value=5.0,
        )
        values = pr.generate_values()
        assert len(values) >= 1
        assert values[0] == pytest.approx(5.0)


class TestParameterSpace:
    """Test ParameterSpace initialization, validation, and generation."""

    def test_parameter_space_default_initialization(self):
        """Test ParameterSpace with default ranges."""
        ps = ParameterSpace()
        assert len(ps.ranges) == 4
        assert "lookback_period" in ps.ranges
        assert "zscore_entry" in ps.ranges
        assert "zscore_exit" in ps.ranges
        assert "min_correlation" in ps.ranges

    def test_parameter_space_custom_ranges(self):
        """Test ParameterSpace with custom ranges."""
        custom_ranges = {
            "lookback_period": {"min": 10, "max": 100, "step": 10, "current": 50},
            "zscore_entry": {"min": 1.0, "max": 3.0, "step": 0.25, "current": 2.0},
            "zscore_exit": {"min": 0.1, "max": 1.0, "step": 0.1, "current": 0.5},
            "min_correlation": {"min": 0.5, "max": 0.9, "step": 0.05, "current": 0.7},
        }
        ps = ParameterSpace(custom_ranges=custom_ranges)
        assert ps.ranges["lookback_period"].min_value == 10

    def test_parameter_space_missing_required_parameter(self):
        """Test ParameterSpace validates custom_ranges against defaults."""
        # This tests that if we don't provide a parameter in custom_ranges,
        # it still gets merged with DEFAULT_RANGES, so all parameters are present
        custom_ranges = {
            "lookback_period": {"min": 10, "max": 100, "step": 10, "current": 50},
            # Missing zscore_entry, zscore_exit, min_correlation but they'll be filled from defaults
        }
        ps = ParameterSpace(custom_ranges=custom_ranges)
        # Should have all 4 parameters
        assert len(ps.ranges) == 4

    def test_parameter_space_validate_valid_params(self):
        """Test validation of valid parameters."""
        ps = ParameterSpace()
        params = {
            "lookback_period": 50.0,
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        assert ps.validate(params) is True

    def test_parameter_space_validate_constraint_violation(self):
        """Test validation rejects zscore_exit >= zscore_entry."""
        ps = ParameterSpace()
        # zscore_exit >= zscore_entry should fail
        params = {
            "lookback_period": 50.0,
            "zscore_entry": 2.0,
            "zscore_exit": 2.0,  # Should be < 2.0
            "min_correlation": 0.7,
        }
        assert ps.validate(params) is False

    def test_parameter_space_validate_out_of_range(self):
        """Test validation rejects out-of-range values."""
        ps = ParameterSpace()
        params = {
            "lookback_period": 500.0,  # Max is 200
            "zscore_entry": 2.0,
            "zscore_exit": 0.5,
            "min_correlation": 0.7,
        }
        assert ps.validate(params) is False

    def test_parameter_space_validate_missing_parameter(self):
        """Test validation rejects incomplete parameter sets."""
        ps = ParameterSpace()
        params = {
            "lookback_period": 50.0,
            "zscore_entry": 2.0,
            # Missing zscore_exit and min_correlation
        }
        assert ps.validate(params) is False

    def test_parameter_space_generate_grid(self):
        """Test grid generation."""
        custom_ranges = {
            "lookback_period": {"min": 20, "max": 30, "step": 10, "current": 25},
            "zscore_entry": {"min": 1.0, "max": 2.0, "step": 1.0, "current": 1.5},
            "zscore_exit": {"min": 0.1, "max": 0.5, "step": 0.4, "current": 0.3},
            "min_correlation": {"min": 0.7, "max": 0.8, "step": 0.1, "current": 0.75},
        }
        ps = ParameterSpace(custom_ranges=custom_ranges)
        grid = ps.generate_grid()
        
        # Should have some results
        assert len(grid) > 0
        
        # All results should be valid
        for params in grid:
            assert ps.validate(params)

    def test_parameter_space_generate_grid_constraint_filtering(self):
        """Test grid generation filters constraint violations."""
        custom_ranges = {
            "lookback_period": {"min": 20, "max": 30, "step": 10, "current": 25},
            "zscore_entry": {"min": 1.0, "max": 2.0, "step": 1.0, "current": 1.5},
            "zscore_exit": {"min": 0.5, "max": 2.0, "step": 0.5, "current": 1.0},
            "min_correlation": {"min": 0.7, "max": 0.8, "step": 0.1, "current": 0.75},
        }
        ps = ParameterSpace(custom_ranges=custom_ranges)
        grid = ps.generate_grid(validate_constraints=True)
        
        # Check that all results satisfy constraint
        for params in grid:
            assert params["zscore_exit"] < params["zscore_entry"]

    def test_parameter_space_generate_random(self):
        """Test random sampling."""
        ps = ParameterSpace()
        samples = ps.generate_random(n_samples=50, seed=42)
        
        assert len(samples) > 0
        assert len(samples) <= 50
        
        # All samples should be valid
        for params in samples:
            assert ps.validate(params)

    def test_parameter_space_generate_random_reproducibility(self):
        """Test random sampling with seed produces reproducible results."""
        ps1 = ParameterSpace()
        samples1 = ps1.generate_random(n_samples=20, seed=42)
        
        ps2 = ParameterSpace()
        samples2 = ps2.generate_random(n_samples=20, seed=42)
        
        # Should produce identical results with same seed
        assert len(samples1) == len(samples2)
        for p1, p2 in zip(samples1, samples2):
            for key in p1.keys():
                assert p1[key] == pytest.approx(p2[key], rel=1e-5)

    def test_parameter_space_generate_random_different_seeds(self):
        """Test random sampling produces different results with different seeds."""
        ps1 = ParameterSpace()
        samples1 = ps1.generate_random(n_samples=50, seed=42)
        
        ps2 = ParameterSpace()
        samples2 = ps2.generate_random(n_samples=50, seed=43)
        
        # Different seeds should produce mostly different samples
        # (not guaranteed, but highly likely with large parameter space)
        different_count = 0
        for p1, p2 in zip(samples1, samples2):
            if p1 != p2:
                different_count += 1
        
        assert different_count > 0  # At least some differences

    def test_parameter_space_get_bounds(self):
        """Test bounds retrieval."""
        ps = ParameterSpace()
        bounds = ps.get_bounds()
        
        assert len(bounds) == 4
        assert bounds["lookback_period"] == (20, 200)
        assert bounds["zscore_entry"] == (1.0, 4.0)
        assert bounds["zscore_exit"] == (0.1, 1.5)
        assert bounds["min_correlation"] == (0.5, 0.95)

    def test_parameter_space_get_current_values(self):
        """Test current values retrieval."""
        ps = ParameterSpace()
        current = ps.get_current_values()
        
        assert current["lookback_period"] == 50
        assert current["zscore_entry"] == 2.0
        assert current["zscore_exit"] == 0.5
        assert current["min_correlation"] == 0.7

    def test_parameter_space_repr(self):
        """Test string representation."""
        ps = ParameterSpace()
        repr_str = repr(ps)
        
        assert "ParameterSpace:" in repr_str
        assert "lookback_period" in repr_str
        assert "zscore_entry" in repr_str


class TestParameterSpaceIntegration:
    """Integration tests for parameter space operations."""

    def test_grid_and_random_both_valid(self):
        """Test that both grid and random generation produce valid params."""
        ps = ParameterSpace()
        
        grid = ps.generate_grid()
        random = ps.generate_random(n_samples=100)
        
        # All grid and random samples should be valid
        for params in grid:
            assert ps.validate(params), f"Invalid grid params: {params}"
        
        for params in random:
            assert ps.validate(params), f"Invalid random params: {params}"

    def test_parameter_space_large_grid(self):
        """Test grid generation with full default ranges."""
        ps = ParameterSpace()
        grid = ps.generate_grid()
        
        # Should generate reasonable number of combinations
        # lookback: 37 values, zscore_entry: 13, zscore_exit: varies (constraint filtered),
        # min_correlation: 10
        assert len(grid) > 100
        assert len(grid) < 100000  # Sanity check

    def test_parameter_space_extreme_ranges(self):
        """Test parameter space with extreme but valid ranges."""
        custom_ranges = {
            "lookback_period": {"min": 1, "max": 1000, "step": 100, "current": 500},
            "zscore_entry": {"min": 0.5, "max": 10.0, "step": 1.0, "current": 2.0},
            "zscore_exit": {"min": 0.1, "max": 5.0, "step": 1.0, "current": 0.5},
            "min_correlation": {"min": 0.0, "max": 0.99, "step": 0.1, "current": 0.5},
        }
        ps = ParameterSpace(custom_ranges=custom_ranges)
        
        # Should still validate correctly
        params = ps.get_current_values()
        assert ps.validate(params)
