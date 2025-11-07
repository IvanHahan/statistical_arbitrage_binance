"""Parameter optimization module for statistical arbitrage strategy."""

from src.optimization.orchestrator import BacktestOrchestrator
from src.optimization.parameter_space import ParameterRange, ParameterSpace
from src.optimization.report_generator import ReportGenerator
from src.optimization.results import (
    InteractionResult,
    MonteCarloResult,
    OptimizationResult,
    SensitivityResult,
    WalkForwardReport,
)
from src.optimization.sensitivity_analyzer import SensitivityAnalyzer
from src.optimization.walkforward import WalkForwardOptimizer

__version__ = "1.0.0"
__all__ = [
    "ParameterSpace",
    "ParameterRange",
    "BacktestOrchestrator",
    "WalkForwardOptimizer",
    "SensitivityAnalyzer",
    "ReportGenerator",
    "OptimizationResult",
    "WalkForwardReport",
    "SensitivityResult",
    "InteractionResult",
    "MonteCarloResult",
]
