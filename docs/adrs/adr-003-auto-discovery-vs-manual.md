# ADR-003: Auto-Discovery vs Manual Discovery Modes

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-05-24 |
| **Author** | Ivan Hahanov |

---

## Context

The pair discovery system (ADR-001) can be triggered in two ways: manually by an operator via the Telegram bot, or automatically by a background scheduler when existing pairs expire. Both modes exist to serve different operational needs, but supporting both raises questions about safety, control, and when each is appropriate. This ADR documents why both are supported, the guards around auto-discovery, and the notification requirements for each.

## Decision

We support **both manual and auto-discovery modes simultaneously**. The operator chooses per-strategy via a Telegram toggle, and can switch modes at any time.

### Manual Mode (Default)

Triggered by the operator pressing `🔍 Discover Pairs` in Telegram. The full flow is:

1. Select asset universe (Top 20/50, or current symbols)
2. Select lookback period (7/30/90 days)
3. Engine scans all pairs (takes 30–60s)
4. Operator reviews ranked results and toggles ☑/☐ per pair
5. Operator confirms selection — strategy is updated with chosen pairs

**When to use:** When the operator wants full control over which pairs trade, after a market event, or when first configuring a strategy.

### Auto-Discovery Mode

Enabled via a Telegram toggle (`🤖 Auto: ON/OFF`). When enabled:

1. A background `AutoDiscoveryScheduler` wakes every 15 minutes
2. Checks if all pairs for the strategy have expired
3. If expired (or no pairs exist), triggers full discovery with `auto_select_lookback_days`
4. Automatically selects top `discovery_engine.max_pairs` by score — no operator confirmation
5. Updates the strategy and sends a Telegram notification

**When to use:** For hands-off operation where the operator trusts the statistical filters to produce viable pairs and wants the system to self-heal after expiry.

## Safety Guards for Auto-Discovery

Auto-discovery operates without human review, so it carries higher risk. The following guards limit that risk:

| Guard | Mechanism | Purpose |
|---|---|---|
| **Filter thresholds** | Same `min_correlation`, `max_adf_pvalue`, `max_half_life` as manual mode | Ensures only statistically sound pairs are selected automatically |
| **Max pairs cap** | `discovery_engine.max_pairs` (default 10) | Limits capital exposure; prevents over-allocation if discovery finds many marginal pairs |
| **Expiry model** | `expiry = lookback_hours * expiry_factor` (default 0.5) | Forces periodic re-validation; pairs cannot trade indefinitely without fresh data |
| **Scheduler interval** | 15-minute check cycle | Limits how often auto-discovery can trigger; prevents rapid churn during volatile periods |
| **Failure notification** | Telegram alert if discovery finds no pairs or errors | Operator is informed of problems even in auto mode |
| **Per-strategy toggle** | `auto_select` is a strategy-level config, not global | Operator can enable auto-discovery for some strategies while keeping others manual |
| **No forced position closure** | Expiry only blocks *new* entries; existing positions exit normally per strategy logic | Prevents auto-discovery from disrupting in-flight trades |

## Notification Requirements

Both modes must keep the operator informed. The notification matrix is:

| Event | Manual | Auto-Discovery |
|---|---|---|
| Discovery started | Bot shows "🔍 Scanning..." | Silent (background task) |
| Discovery complete | Bot shows ranked list with toggles | Telegram: `🔄 Auto-Discovery Complete` with pair list and expiry |
| No pairs found | Bot: "No valid pairs found" | Telegram: warning with retry interval |
| Strategy updated | Bot: "✅ Strategy updated with N pairs" | Included in completion notification |
| Discovery error | Inline error in bot | Telegram: `⚠️ Auto-discovery failed` with error snippet |
| Pairs expired | N/A (operator triggered the replacement) | Implicit — next check triggers rediscovery |

## Rationale

- **Manual mode is the safe default.** The operator sees the statistical profile of each candidate pair before committing capital. This is essential during unusual market conditions, after a regime change, or when the operator has domain knowledge the statistical filters cannot encode.
- **Auto-discovery reduces operational toil.** For stable market regimes, manually re-running discovery every 1–2 weeks is repetitive. Auto-discovery handles the expiry→rediscovery cycle autonomously, with the same filters the operator would have applied.
- **The toggle is per-strategy, not global.** This allows a portfolio approach: one strategy in auto mode for standard pairs, another in manual mode for exotic or experimental universes.
- **The 15-minute check interval is conservative.** Pairs are valid for days to weeks (default 15 days for 30-day lookback). A 15-minute poll is frequent enough to catch expiry promptly without wasting cycles.

## Alternatives Considered

| Approach | Why Not Chosen |
|---|---|
| **Auto-only (no manual)** | Removes operator control. Statistical filters can produce false positives during market stress; human review is a valuable last line of defense. |
| **Manual-only (no auto)** | Requires operator to remember to re-discover before expiry. Easy to miss, leading to idle strategies and missed opportunities. |
| **Auto-discovery on every expiry with no cap** | Could select too many pairs or select poor pairs during volatile periods. The `discovery_engine.max_pairs` cap and filter thresholds prevent this. |
| **Email/SMS notifications instead of Telegram** | Telegram is already the primary UI for the bot. Adding a second notification channel increases complexity without clear benefit. |

## Consequences

### Positive

- Operators can choose the level of automation that matches their trust in the system and their availability.
- Auto-discovery ensures strategies do not sit idle after pair expiry.
- Manual mode provides a safety valve during uncertain markets.
- The per-strategy toggle supports mixed portfolios with different governance models.

### Negative / Risks

- **Auto-discovery may select pairs the operator disagrees with.** The statistical criteria are objective but may miss qualitative factors (e.g., upcoming token unlocks, exchange delisting risk). Mitigation: operator can disable auto mode anytime via Telegram.
- **Notification fatigue.** If auto-discovery fails repeatedly (e.g., no valid pairs during a crash), the operator receives repeated warnings. Mitigation: the scheduler logs failures but only notifies once per failure state; repeated failures in the same check cycle are deduplicated.
- **Toggle state is in-memory.** A bot restart loses whether auto mode was enabled. Mitigation: `pair_source.auto_select` is part of the strategy config dataclass; persistence is a future enhancement.

## References

- ADR-001: Pair Discovery Algorithm
- ADR-002: Runtime Pair Updates
- `AutoDiscoveryScheduler` — background scheduler implementation
- `PairSourceConfig.auto_select` — per-strategy toggle
