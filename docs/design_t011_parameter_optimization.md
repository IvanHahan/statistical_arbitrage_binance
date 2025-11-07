# T-011 Design: Strategy Parameter Optimization

**Version:** 1.0  
**Author:** AI Assistant  
**Date:** 2025-11-07  
**Status:** Design Phase  
**Acceptance Criteria Source:** tracker.md § T-011

---

## Purpose

Design and implement a comprehensive parameter optimization framework for the PairsStrategy statistical arbitrage trading system. This task delivers data-driven recommendations for optimal strategy parameter ranges under various market conditions through historical analysis, sensitivity analysis, and walk-forward validation.

---

## 1. Problem Statement

### Current State
- PairsStrategy uses fixed parameters: `lookback_period=50`, `zscore_entry=2.0`, `zscore_exit=0.5`, `min_correlation=0.7`
- Parameters were chosen based on domain knowledge, not validated against historical data
- No systematic analysis of parameter sensitivity or parameter interactions
- Unknown which parameter ranges maximize Sharpe ratio, minimize drawdown, or adapt to market regimes

### Research Questions
1. What parameter ranges maximize Sharpe ratio on historical data?
2. How do parameter interactions affect strategy performance? (e.g., does longer lookback require higher/lower zscore_entry?)
3. Which parameters are most sensitive to market conditions?
4. Can we identify market regime-dependent parameter sets?
5. How does walk-forward parameter selection compare to fixed parameters?

### Deliverables
✅ Historical analysis of optimal strategy parameters  
✅ Monte Carlo simulation for parameter sensitivity analysis  
✅ Walk-forward optimization methodology implementation  
✅ Documentation of optimal parameter ranges and market conditions  
✅ Automated parameter tuning recommendations  
✅ Strategy performance comparison across parameter sets

---

## 2. Architecture Overview

### 2.1 Component Breakdown

```
┌─────────────────────────────────────────────────────────────────────┐
│                     Parameter Optimization System                   │
├─────────────────────────────────────────────────────────────────────┤
│                                                                     │
│  ┌──────────────────────────┐  ┌──────────────────────────┐       │
│  │ ParameterSpace           │  │ OptimizationConfig       │       │
│  │ - Defines search ranges  │  │ - Grid/Random search     │       │
│  │ - Constraints            │  │ - Walk-forward config    │       │
│  │ - Validation             │  │ - Monte Carlo settings   │       │
│  └──────────────────────────┘  └──────────────────────────┘       │
│                │                                │                  │
│                └────────────────┬────────────────┘                 │
│                                 ▼                                  │
│                     ┌──────────────────────────┐                 │
│                     │ ParameterSearchEngine    │                 │
│                     │ - Grid search            │                 │
│                     │ - Random search          │                 │
│                     │ - Bayesian (future)      │                 │
│                     └──────────────────────────┘                 │
│                                 │                                  │
│                      ┌──────────┴──────────┐                     │
│                      ▼                     ▼                     │
│        ┌────────────────────────┐  ┌────────────────────────┐   │
│        │ BacktestOrchestrator    │  │ WalkForwardOptimizer   │   │
│        │ - Run backtests         │  │ - Split data into      │   │
│        │ - Aggregate results     │  │   train/test periods   │   │
│        │ - Calculate metrics     │  │ - Optimize on train    │   │
│        │                         │  │ - Validate on test     │   │
│        └────────────────────────┘  └────────────────────────┘   │
│                                 │                                  │
│                                 ▼                                  │
│        ┌──────────────────────────────────────────────┐           │
│        │ SensitivityAnalyzer                          │           │
│        │ - 1-D sensitivity curves                     │           │
│        │ - 2-D interaction heatmaps                  │           │
│        │ - Monte Carlo simulations                   │           │
│        │ - Parameter correlation analysis            │           │
│        └──────────────────────────────────────────────┘           │
│                                 │                                  │
│                                 ▼                                  │
│        ┌──────────────────────────────────────────────┐           │
│        │ ReportGenerator                              │           │
│        │ - Findings report (markdown)                │           │
│        │ - CSV exports (param sets + metrics)        │           │
│        │ - JSON results (detailed)                   │           │
│        │ - Visualization specs (matplotlib/plotly)   │           │
│        └──────────────────────────────────────────────┘           │
│                                                                     │
└─────────────────────────────────────────────────────────────────────┘
```

### 2.2 Data Flow

```
Historical Market Data (TimescaleDB)
        │
        ▼
ParameterSearchEngine generates parameter combinations
        │
        ├─ Grid Search: All combinations of {lookback, zscore_entry, zscore_exit, min_correlation}
        ├─ Random Search: N random samples from parameter space
        └─ (Bayesian: Future enhancement)
        │
        ▼
For Each Parameter Set:
        │
        ├─ BacktestOrchestrator.run_backtest(params)
        │   └─ BacktestEngine.execute() → backtest report
        │
        ├─ PerformanceMetricsCalculator → {sharpe, drawdown, win_rate, ...}
        │
        └─ Store result: {params, metrics, trades}
        │
        ▼
Walk-Forward Optimization (time-series validation):
        │
        ├─ Split historical data into:
        │   - Training periods (optimization on these)
        │   - Testing periods (validation on these)
        │
        ├─ For each fold:
        │   ├─ Optimize parameters on training data
        │   ├─ Test optimized parameters on test data
        │   └─ Record out-of-sample metrics
        │
        └─ Calculate out-of-sample Sharpe, drawdown
        │
        ▼
Sensitivity Analysis:
        │
        ├─ 1-D curves: Vary one parameter, hold others fixed at optimum
        ├─ 2-D heatmaps: Vary pairs of parameters, show metric surface
        ├─ Monte Carlo: Resample parameter space with perturbations
        └─ Correlation: Parameter correlation with performance metrics
        │
        ▼
Report Generation:
        │
        ├─ Findings report (markdown) with recommendations
        ├─ CSV exports for plotting/analysis
        ├─ JSON detailed results
        └─ Visualization specs
```

---

## 3. Parameter Space Definition

### 3.1 Optimization Parameters

Optimize these PairsStrategy parameters:

| Parameter | Current | Min | Max | Step | Description |
|-----------|---------|-----|-----|------|-------------|
| `lookback_period` | 50 | 20 | 200 | 5 | Rolling window size for correlation/z-score |
| `zscore_entry` | 2.0 | 1.0 | 4.0 | 0.25 | Entry signal threshold (higher = fewer signals) |
| `zscore_exit` | 0.5 | 0.1 | 1.5 | 0.1 | Exit signal threshold (must be < zscore_entry) |
| `min_correlation` | 0.7 | 0.5 | 0.95 | 0.05 | Minimum correlation to generate signals |

### 3.2 Constraints

- `zscore_exit < zscore_entry` (enforced)
- `lookback_period >= 10` (need minimum history)
- `min_correlation` in [0, 1]
- `zscore_entry`, `zscore_exit` > 0

### 3.3 Fixed (Non-Optimized) Parameters

These remain fixed during optimization:
- `pair`: ["BTCUSDT", "ETHUSDT"] (single pair focus)
- `initial_balance`: 10000 USDT
- `position_size_pct`: 0.5 (50% per leg)
- `fees_pct`: 0.001 (0.1% Binance maker fee)
- `slippage_pct`: 0.0005 (0.05% additional slippage)

---

## 4. Search Methodologies

### 4.1 Grid Search

**Purpose:** Exhaustive search for guaranteed global optimum (if sufficient resolution)  
**Approach:** Iterate all combinations of parameter values using step sizes

**Parameters:**
- `lookback_period`: [20, 25, 30, ..., 200] → 37 values
- `zscore_entry`: [1.0, 1.25, 1.5, ..., 4.0] → 13 values
- `zscore_exit`: [0.1, 0.2, 0.3, ..., 1.5] → 15 values (filtered by constraint)
- `min_correlation`: [0.5, 0.55, 0.6, ..., 0.95] → 10 values

**Total combinations:** ~37 × 13 × 15 × 10 ≈ **72,150 parameter sets** (computationally expensive)

**Optimization:**
- Adaptive step sizing (coarser steps initially, finer near optimum)
- Parallel backtest execution (process multiple parameter sets concurrently)
- Early stopping on convergence

### 4.2 Random Search

**Purpose:** Faster exploration with probabilistic coverage of parameter space  
**Approach:** Sample N random parameter combinations, evaluate each

**Parameters:**
- `n_samples`: 1000 (configurable)
- Uniform random sampling across parameter ranges
- Constraint satisfaction: re-sample if `zscore_exit >= zscore_entry`

**Advantages:**
- 10-100x faster than grid search
- Efficient for high-dimensional spaces
- Empirically shown to find good solutions in fewer evaluations

**Optimization:**
- Importance sampling: weighted by distance from constraints
- Cluster similar good solutions for focused follow-up

### 4.3 Walk-Forward Optimization

**Purpose:** Validate parameter selections with time-series data (prevent overfitting)  
**Approach:** Divide historical data into expanding training and testing windows

**Methodology:**
```
Training:  [-----T1-----]
           [-----T1-----][--Test1--]
                    [-----T2-----][--Test2--]
                             [-----T3-----][--Test3--]
                                      [-----T4-----][--Test4--]
```

**Configuration:**
- `training_window`: 3 months (90 days)
- `testing_window`: 1 month (30 days)
- `rebalance_period`: Monthly
- Number of folds: Determined by available data

**Process:**
1. For each fold:
   - Optimize parameters on training data (grid/random search)
   - Record best in-sample parameters and metrics
   - Test best parameters on test data
   - Record out-of-sample metrics (Sharpe, drawdown, etc.)
2. Compare in-sample vs out-of-sample to detect overfitting
3. Calculate average out-of-sample performance across folds
4. Recommend parameters with best OOS performance

---

## 5. Sensitivity Analysis

### 5.1 One-Dimensional Sensitivity

**Purpose:** Understand individual parameter impact  
**Approach:** Fix optimal parameters, vary one parameter across its range, plot metric curves

**For each parameter:**
- Hold others at optimum values
- Evaluate metric at regular intervals
- Generate sensitivity curve showing: metric vs parameter value
- Identify performance plateaus, cliffs, or sweet spots

**Output:** 4 curves (one per parameter) showing Sharpe, Drawdown, Win Rate, Profit Factor

### 5.2 Two-Dimensional Parameter Interactions

**Purpose:** Detect parameter interactions (do parameters affect each other?)  
**Approach:** Create heatmaps showing how pairs of parameters jointly affect performance

**Example Heatmaps:**
```
lookback_period vs zscore_entry:
             zscore_entry
             1.0  1.5  2.0  2.5  3.0  3.5  4.0
lookback 20  [Sharpe values in matrix]
        50
       100
       150
       200
```

**Interpretation:**
- Bright spots = high Sharpe (good combinations)
- Dark spots = low Sharpe (avoid combinations)
- Patterns reveal whether parameters are independent or interact

### 5.3 Monte Carlo Sensitivity

**Purpose:** Quantify robustness under parameter perturbations  
**Approach:** 
1. Start from optimal parameters
2. Add random Gaussian noise (small perturbations)
3. Run backtest for each perturbed set
4. Calculate distribution of metrics

**Analysis:**
- Tight distribution = robust parameters (small perturbations don't hurt)
- Broad distribution = fragile parameters (sensitive to changes)
- Quantiles: [5th, 25th, 50th, 75th, 95th] percentiles

---

## 6. Core Components

### 6.1 ParameterSpace Class

```python
@dataclass
class ParameterRange:
    """Range definition for a single parameter."""
    name: str
    min_value: float
    max_value: float
    step: float
    current_value: float

class ParameterSpace:
    """Defines and validates parameter search space."""
    
    def __init__(self):
        self.ranges = {
            'lookback_period': ParameterRange(...),
            'zscore_entry': ParameterRange(...),
            'zscore_exit': ParameterRange(...),
            'min_correlation': ParameterRange(...)
        }
    
    def generate_grid(self) -> List[Dict]:
        """Generate all grid points (with constraint filtering)."""
    
    def generate_random(self, n_samples: int) -> List[Dict]:
        """Generate random parameter sets."""
    
    def validate(self, params: Dict) -> bool:
        """Check constraints (zscore_exit < zscore_entry, etc.)."""
```

### 6.2 BacktestOrchestrator Class

```python
class BacktestOrchestrator:
    """Orchestrate and aggregate backtest runs for parameter sets."""
    
    async def run_backtest_set(
        self, 
        parameter_sets: List[Dict], 
        date_range: Tuple[datetime, datetime]
    ) -> List[OptimizationResult]:
        """Run backtests for multiple parameter sets."""
        # Parallel execution using asyncio.gather()
    
    def aggregate_results(
        self, 
        results: List[OptimizationResult]
    ) -> DataFrame:
        """Aggregate results into pandas DataFrame."""
    
    def find_pareto_frontier(
        self, 
        results: DataFrame
    ) -> DataFrame:
        """Find non-dominated solutions (high Sharpe, low Drawdown)."""
```

### 6.3 WalkForwardOptimizer Class

```python
class WalkForwardOptimizer:
    """Implement walk-forward validation methodology."""
    
    def __init__(
        self,
        train_window_days: int = 90,
        test_window_days: int = 30,
        rebalance_period_days: int = 30
    ):
        pass
    
    async def run_walkforward(
        self,
        market_data: DataFrame,
        parameter_space: ParameterSpace,
        search_method: str = 'grid'
    ) -> WalkForwardReport:
        """Execute walk-forward optimization."""
        # For each fold:
        #   - Optimize on training data
        #   - Validate on test data
        #   - Record results
    
    def analyze_overfitting(
        self,
        in_sample_metrics: List[float],
        out_of_sample_metrics: List[float]
    ) -> Dict:
        """Detect overfitting (in-sample >> out-of-sample)."""
```

### 6.4 SensitivityAnalyzer Class

```python
class SensitivityAnalyzer:
    """Analyze parameter sensitivity and interactions."""
    
    async def calculate_1d_sensitivity(
        self,
        optimal_params: Dict,
        market_data: DataFrame
    ) -> Dict:
        """Generate 1-D sensitivity curves for each parameter."""
    
    async def calculate_2d_interactions(
        self,
        optimal_params: Dict,
        market_data: DataFrame
    ) -> Dict:
        """Generate 2-D heatmaps for parameter pairs."""
    
    async def monte_carlo_robustness(
        self,
        optimal_params: Dict,
        n_samples: int = 1000,
        perturbation_std: float = 0.1
    ) -> Dict:
        """Quantify robustness to parameter perturbations."""
    
    def parameter_correlation_with_metrics(
        self,
        results: DataFrame
    ) -> Dict:
        """Calculate correlation between parameters and metrics."""
```

### 6.5 ReportGenerator Class

```python
class ReportGenerator:
    """Generate optimization findings and recommendations."""
    
    def generate_findings_report(
        self,
        optimal_params: Dict,
        metrics: Dict,
        sensitivity: Dict,
        walkforward: WalkForwardReport
    ) -> str:
        """Generate markdown findings report."""
        # Include:
        # - Executive summary (optimal params + performance)
        # - Methodology (grid/random search, walk-forward)
        # - Results (Sharpe, drawdown, vs baseline)
        # - Sensitivity analysis (1D, 2D, Monte Carlo)
        # - Market regime analysis (do optimal params vary by time?)
        # - Recommendations (which params to use in production)
    
    def export_results_csv(self, results: DataFrame) -> str:
        """Export parameter sets + metrics as CSV."""
    
    def export_results_json(self, results: Dict) -> str:
        """Export detailed results as JSON."""
    
    def generate_heatmap_specs(
        self,
        heatmaps: Dict
    ) -> List[Dict]:
        """Generate matplotlib/plotly specs for heatmaps."""
```

---

## 7. CLI Interface

### 7.1 Command: `python scripts/optimize_strategy.py`

```bash
# Full optimization pipeline
python scripts/optimize_strategy.py \
    --search-method grid \                    # grid|random
    --n-samples 1000 \                        # for random search
    --output-dir ./optimization_results \
    --date-range 2025-01-01 2025-11-05

# With walk-forward validation
python scripts/optimize_strategy.py \
    --search-method random \
    --n-samples 500 \
    --walkforward \
    --train-window 90 \
    --test-window 30

# Sensitivity analysis only (on existing results)
python scripts/optimize_strategy.py \
    --sensitivity-only \
    --result-file ./optimization_results/results.json

# Monte Carlo robustness analysis
python scripts/optimize_strategy.py \
    --monte-carlo \
    --n-samples 1000 \
    --perturbation-std 0.15
```

---

## 8. Output Artifacts

### 8.1 Reports

**Findings Report** (`optimization_results/FINDINGS.md`):
- Executive summary with optimal parameters
- Methodology overview
- In-sample results (Sharpe, drawdown, win rate for optimal params)
- Out-of-sample results (walk-forward validation)
- Sensitivity analysis findings
- Market regime observations
- Recommendations for production deployment

**Parameter Comparison** (`optimization_results/parameter_comparison.csv`):
```
lookback_period,zscore_entry,zscore_exit,min_correlation,sharpe,drawdown,win_rate,profit_factor
50,2.0,0.5,0.7,1.45,0.08,0.52,1.8
60,2.25,0.4,0.65,1.52,0.07,0.55,1.95
...
```

### 8.2 Detailed Results

**Results JSON** (`optimization_results/results.json`):
- All parameter sets tested
- Full metrics for each: sharpe, drawdown, win_rate, profit_factor, trades, return
- Walk-forward folds and metrics
- Sensitivity curves (1D, 2D)
- Monte Carlo distribution statistics

### 8.3 Visualizations

**Sensitivity Curves** (matplotlib):
- 4 plots: one per parameter
- X-axis: parameter value, Y-axis: Sharpe/Drawdown/Win Rate
- Show optimal point highlighted

**Heatmaps** (plotly):
- lookback vs zscore_entry
- lookback vs min_correlation
- zscore_entry vs min_correlation
- zscore_entry vs zscore_exit

---

## 9. Success Criteria & KPIs

### 9.1 Code Quality
- ✅ Unit tests: ≥80% coverage
- ✅ Type hints: 100% (mypy compatible)
- ✅ Async/await: All I/O non-blocking
- ✅ Logging: All major operations logged

### 9.2 Optimization Results
- ✅ Find parameter set with Sharpe ≥ 1.5 on training data
- ✅ Walk-forward out-of-sample Sharpe ≥ 1.0
- ✅ Maximum drawdown ≤ 10%
- ✅ Identify at least 2-3 parameter combinations with similar performance

### 9.3 Analysis Quality
- ✅ Sensitivity curves show clear peaks (optimal points)
- ✅ Heatmaps reveal parameter interactions (or independence)
- ✅ Monte Carlo shows robustness metrics
- ✅ Overfitting detection: in-sample > out-of-sample by <30%

### 9.4 Documentation
- ✅ Design document (this file) complete
- ✅ Findings report with actionable recommendations
- ✅ User guide for running optimization
- ✅ Inline code documentation and type hints

---

## 10. Dependencies & Integration

### 10.1 Required Components
- ✅ BacktestEngine (T-009): Provides backtest() method
- ✅ PerformanceMetricsCalculator (T-009): Calculates metrics
- ✅ PairsStrategy (T-005): Strategy implementation
- ✅ Database (T-002): Historical market data in TimescaleDB
- ✅ Configuration system (T-001): YAML config management

### 10.2 New Dependencies
- `pandas`: Data manipulation, results aggregation
- `numpy`: Statistical calculations, array operations
- `scipy.stats`: Statistical functions (correlation, percentiles)
- `matplotlib` / `plotly`: Visualization (optional, deferred to Phase 2)

### 10.3 Configuration Integration
- `config/optimization.yaml`: New config file with parameter ranges, search settings

---

## 11. Implementation Phases

### Phase 1: Core Optimization Engine (Immediate)
- ParameterSpace, ParameterSearchEngine (grid/random)
- BacktestOrchestrator for parallel backtest runs
- Basic result aggregation and ranking
- Unit tests (≥80% coverage)

### Phase 2: Walk-Forward Validation (Immediate)
- WalkForwardOptimizer with time-series splitting
- Out-of-sample metric tracking
- Overfitting detection

### Phase 3: Sensitivity Analysis (Immediate)
- 1-D sensitivity curves
- 2-D heatmap generation
- Monte Carlo robustness analysis

### Phase 4: Reporting & Documentation (Immediate)
- ReportGenerator for markdown/CSV/JSON output
- Findings report generation
- User guide and inline documentation

### Phase 5: Future Enhancements (Post-MVP)
- Bayesian optimization (Gaussian processes)
- Market regime detection (use optimal parameters per regime)
- Real-time parameter rebalancing
- Multi-pair optimization

---

## 12. Testing Strategy

### 12.1 Unit Tests
- ParameterSpace validation and generation
- Search engine parameter generation (grid, random)
- BacktestOrchestrator result aggregation
- WalkForwardOptimizer fold generation
- SensitivityAnalyzer calculations
- ReportGenerator output formatting

### 12.2 Integration Tests
- End-to-end optimization pipeline
- Backtest execution with parameter sets
- Walk-forward optimization complete cycle
- Report generation with real data

### 12.3 Test Coverage Targets
- `src/optimization/parameter_space.py`: ≥85%
- `src/optimization/search_engine.py`: ≥85%
- `src/optimization/orchestrator.py`: ≥80%
- `src/optimization/walkforward.py`: ≥80%
- `src/optimization/sensitivity.py`: ≥80%
- `src/optimization/reporting.py`: ≥80%

---

## 13. Risk Mitigation

### Risk: Overfitting to Historical Data
**Mitigation:** Walk-forward validation with time-series splits; out-of-sample testing

### Risk: Computational Complexity
**Mitigation:** Random search over grid; parallel execution; result caching

### Risk: Parameter Space Too Large
**Mitigation:** Start with coarse search; refine around optima; adaptive step sizing

### Risk: Unstable Parameters (high sensitivity)
**Mitigation:** Monte Carlo robustness testing; prefer stable parameters; document instability

---

## 14. Future Enhancements

### 14.1 Bayesian Optimization
- Use Gaussian processes to model parameter → metric relationship
- Active learning: focus evaluation on high-uncertainty regions
- 10-100x more efficient than random search

### 14.2 Market Regime Adaptation
- Detect market regimes (trending vs mean-reverting)
- Optimize parameters per regime
- Dynamically select parameters based on current regime

### 14.3 Multi-Pair Optimization
- Extend beyond BTCUSDT/ETHUSDT
- Optimize pair selection + parameters jointly
- Detect best performing pairs by market condition

### 14.4 Reinforcement Learning
- Use historical performance to train RL agent for parameter selection
- Online learning: agent adapts parameters as market conditions change

---

## 15. Success Metrics

**In Scope for T-011:**
- ✅ Optimal parameters identified (maximize Sharpe ≥ 1.5)
- ✅ Out-of-sample validation (walk-forward Sharpe ≥ 1.0)
- ✅ Sensitivity analysis complete (1D curves, 2D heatmaps, Monte Carlo)
- ✅ Parameter recommendations documented
- ✅ Automation in place (CLI runner)

**Out of Scope:**
- Real-time backtesting and parameter rebalancing (Phase 2)
- Market regime detection and adaptation (Phase 2)
- Bayesian optimization (Phase 3)
- Production deployment with optimized parameters (T-012)

---

## Questions for Implementation

1. **Historical data availability?** How many weeks/months of BTCUSDT/ETHUSDT data in TimescaleDB? (Need ≥6 months for meaningful walk-forward)
2. **Computational constraints?** Target optimization runtime? (e.g., complete within 30 min, 1 hour, 4 hours?)
3. **Parallel execution?** How many concurrent backtests? (Limited by database I/O, CPU)
4. **Output preferences?** Visualizations required? (matplotlib plots, plotly interactive, Jupyter notebook?)
5. **Production decision point?** Is this research-only, or will we deploy recommended parameters to live trading?

