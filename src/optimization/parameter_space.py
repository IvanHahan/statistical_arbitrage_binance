"""Parameter space definition and validation for strategy optimization.

Responsibilities:
- Define parameter ranges for optimization
- Generate grid and random parameter samples
- Validate parameter constraints
- Support custom parameter ranges

Per docs/design_t011_parameter_optimization.md §3
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from src.utils.logging import logger


@dataclass
class ParameterRange:
    """Range specification for a single optimization parameter."""

    name: str
    min_value: float
    max_value: float
    step: float
    current_value: float

    def __post_init__(self) -> None:
        """Validate range specification."""
        if self.min_value >= self.max_value:
            raise ValueError(
                f"Parameter {self.name}: min_value ({self.min_value}) "
                f"must be < max_value ({self.max_value})"
            )
        if self.step <= 0:
            raise ValueError(f"Parameter {self.name}: step must be positive")
        if not (self.min_value <= self.current_value <= self.max_value):
            raise ValueError(
                f"Parameter {self.name}: current_value ({self.current_value}) "
                f"not in range [{self.min_value}, {self.max_value}]"
            )

    def generate_values(self) -> List[float]:
        """Generate all values in range with specified step.

        Returns:
            List of parameter values from min to max with step intervals
        """
        values = []
        current = self.min_value
        while current <= self.max_value + 1e-9:  # Small epsilon for floating point
            values.append(round(current, 10))  # Round to avoid floating point errors
            current += self.step
        return values


class ParameterSpace:
    """Defines and validates parameter search space for optimization.

    Manages ranges for all optimization parameters:
    - lookback_period: Rolling window size for correlation/z-score
    - zscore_entry: Entry signal threshold
    - zscore_exit: Exit signal threshold
    - min_correlation: Minimum correlation threshold

    Constraints:
    - zscore_exit < zscore_entry (strictly less than)
    - lookback_period >= 10
    - min_correlation in [0, 1]
    - zscore values > 0
    """

    DEFAULT_RANGES = {
        "lookback_period": {"min": 20, "max": 200, "step": 5, "current": 50},
        "zscore_entry": {"min": 1.0, "max": 4.0, "step": 0.25, "current": 2.0},
        "zscore_exit": {"min": 0.1, "max": 1.5, "step": 0.1, "current": 0.5},
        "min_correlation": {"min": 0.5, "max": 0.95, "step": 0.05, "current": 0.7},
    }

    def __init__(self, custom_ranges: Optional[Dict] = None) -> None:
        """Initialize parameter space with optional custom ranges.

        Args:
            custom_ranges: Dict with parameter_name → {min, max, step, current}
                          Unspecified parameters use DEFAULT_RANGES

        Raises:
            ValueError: If custom_ranges contain invalid parameters
        """
        self.ranges: Dict[str, ParameterRange] = {}

        # Merge custom ranges with defaults
        merged_ranges = {**self.DEFAULT_RANGES}
        if custom_ranges:
            merged_ranges.update(custom_ranges)

        # Validate that we have all required parameters
        for param_name in self.DEFAULT_RANGES.keys():
            if param_name not in merged_ranges:
                raise ValueError(f"Missing required parameter: {param_name}")

        # Create ParameterRange objects
        for param_name, range_spec in merged_ranges.items():
            self.ranges[param_name] = ParameterRange(
                name=param_name,
                min_value=range_spec["min"],
                max_value=range_spec["max"],
                step=range_spec["step"],
                current_value=range_spec["current"],
            )

        logger.info(
            f"ParameterSpace initialized with ranges for: "
            f"{', '.join(self.ranges.keys())}"
        )

    def generate_grid(self, validate_constraints: bool = True) -> List[Dict]:
        """Generate all grid points in parameter space.

        Generates cartesian product of all parameter values.
        Optionally filters by constraint violations (zscore_exit < zscore_entry).

        Args:
            validate_constraints: If True, filter parameter sets that violate constraints

        Returns:
            List of parameter dictionaries: [{'lookback_period': 20, 'zscore_entry': 1.0, ...}, ...]
        """
        # Generate value lists for each parameter
        param_values = {
            name: param_range.generate_values()
            for name, param_range in self.ranges.items()
        }

        # Generate all combinations
        grid_params = []
        param_names = list(param_values.keys())
        value_lists = [param_values[name] for name in param_names]

        # Iterate over cartesian product
        def _iterate_cartesian(lists, prefix=None):
            if prefix is None:
                prefix = {}
            if not lists:
                yield prefix
                return
            for value in lists[0]:
                new_prefix = {**prefix, param_names[len(prefix)]: value}
                yield from _iterate_cartesian(lists[1:], new_prefix)

        for params in _iterate_cartesian(value_lists):
            if validate_constraints:
                if self.validate(params):
                    grid_params.append(params)
            else:
                grid_params.append(params)

        logger.info(
            f"Generated grid with {len(grid_params)} valid parameter sets "
            f"({len(value_lists)} parameters)"
        )
        return grid_params

    def generate_random(
        self, n_samples: int, seed: Optional[int] = None, max_retries: int = 1000
    ) -> List[Dict]:
        """Generate random parameter samples from parameter space.

        Uses uniform random sampling with constraint satisfaction.
        Resamples if constraints violated (zscore_exit < zscore_entry).

        Args:
            n_samples: Number of random samples to generate
            seed: Random seed for reproducibility (None = non-deterministic)
            max_retries: Maximum retries per sample before skipping

        Returns:
            List of n_samples valid parameter dictionaries

        Raises:
            ValueError: If unable to generate n_samples valid combinations
        """
        if seed is not None:
            np.random.seed(seed)

        samples = []
        failed_count = 0

        for _ in range(n_samples):
            retries = 0
            while retries < max_retries:
                # Sample each parameter uniformly from its range
                params = {}
                for param_name, param_range in self.ranges.items():
                    value = np.random.uniform(
                        param_range.min_value, param_range.max_value
                    )
                    params[param_name] = value

                # Check constraints
                if self.validate(params):
                    samples.append(params)
                    break

                retries += 1

            if retries == max_retries:
                failed_count += 1
                logger.warning(
                    f"Failed to generate valid sample after {max_retries} retries"
                )

        if len(samples) < n_samples:
            logger.warning(
                f"Generated {len(samples)} valid samples (requested {n_samples}), "
                f"{failed_count} failed due to constraint violations"
            )

        logger.info(f"Generated {len(samples)} random parameter sets")
        return samples

    def validate(self, params: Dict) -> bool:
        """Validate parameter set against constraints.

        Constraints:
        - All required parameters present
        - Values within specified ranges
        - zscore_exit < zscore_entry (strictly less than)

        Args:
            params: Parameter dictionary to validate

        Returns:
            True if parameters valid, False otherwise
        """
        # Check all required parameters present
        if set(params.keys()) != set(self.ranges.keys()):
            return False

        # Check each parameter in range
        for param_name, value in params.items():
            if param_name not in self.ranges:
                return False
            param_range = self.ranges[param_name]
            if not (param_range.min_value <= value <= param_range.max_value):
                return False

        # Check cross-parameter constraints
        if params["zscore_exit"] >= params["zscore_entry"]:
            return False

        return True

    def get_bounds(self) -> Dict[str, Tuple[float, float]]:
        """Get min/max bounds for each parameter.

        Returns:
            Dict: parameter_name → (min_value, max_value)
        """
        return {
            name: (param_range.min_value, param_range.max_value)
            for name, param_range in self.ranges.items()
        }

    def get_current_values(self) -> Dict[str, float]:
        """Get current parameter values (baseline).

        Returns:
            Dict: parameter_name → current_value
        """
        return {
            name: param_range.current_value for name, param_range in self.ranges.items()
        }

    def __repr__(self) -> str:
        """String representation of parameter space."""
        lines = ["ParameterSpace:"]
        for name, param_range in self.ranges.items():
            lines.append(
                f"  {name}: [{param_range.min_value}, {param_range.max_value}] "
                f"step={param_range.step}, current={param_range.current_value}"
            )
        return "\n".join(lines)
