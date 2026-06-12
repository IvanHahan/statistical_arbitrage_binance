# ADR-005: Binance Config Unification — Single Config, Placeholder Guard, Locked switch_mode

| Field | Value |
|---|---|
| **Status** | Accepted |
| **Date** | 2026-06-12 |
| **Author** | Ivan Hahanov |
| **Supersedes** | — |
| **Superseded by** | — |

---

## Context

The live / testnet switching path has four independent defects that
were surfaced by a 2026-06-12 audit. Each is small. Together they make
the mode switch unsafe, and they are tangled by one structural risk.

### Defect 1 — env-var path is broken

`BinanceClientConfig` declares `env_prefix = "binance_"` but the
parent `Settings` class has **no** `env_nested_delimiter`. Without
the delimiter, pydantic-settings does not flatten nested env vars.
As a result, the `BINANCE_TESTNET_API_KEY` style variables that
`.env.template` ships are silently ignored: `BinanceClientConfig`
reads `""` for every key, the guard at `binance_client.py:194-197`
rejects the empty string, and the bot fails to start. Operators
either give up or hand-edit the code.

### Defect 2 — three env-var templates disagree

The three env-var templates in the repo use three different
conventions:

| Template | Variables |
|---|---|
| `.env.template` | `BINANCE_API_KEY`, `BINANCE_SECRET_KEY`, `BINANCE_TESTNET` |
| `.env.staging.tmpl` | `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `BINANCE_USE_TESTNET` |
| `.env.production.tmpl` | `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `BINANCE_USE_TESTNET` |
| `docker-compose.prod.yml` | `BINANCE_TESTNET_API_KEY`, `BINANCE_TESTNET_API_SECRET`, `BINANCE_LIVE_API_KEY`, `BINANCE_LIVE_API_SECRET`, `BINANCE_TESTNET` |

None of these match the actual pydantic-settings field names
(`binance_testnet_api_key`, etc., which need the
`env_nested_delimiter` to be picked up). All three conventions are
dead letters.

### Defect 3 — dead code and a confusing `_off` suffix

- `BinanceClient.set_testnet()` (`binance_client.py:213-223`) is
  unreferenced: the only caller is the test suite, and even there it
  is bypassed in favour of mutating `config.binance.testnet` directly.
- `init_binance_rest_client` / `init_binance_ws_client` in
  `src/infra/exchange/__init__.py:38-59` wrap a global
  `_binance_rest_client` / `_binance_ws_client` that nothing in the
  production hot path uses. `init_execution_engine` was the only
  caller of the REST global and was itself unreferenced.
- `binance_ws_client_off.py` ships a class aliased as
  `BinanceWebSocketClientOff` (`__init__.py:7`) — a name that
  implies a "main" WS client exists. It does not. The `_off` suffix
  is a fossil of an earlier split.

### Defect 4 — placeholder API keys pass the guard

`BinanceClient.__init__` (line 196-197) rejects only the empty
string. `.env.template:10-12` ships
`BINANCE_API_KEY=your_api_key_here`; that is truthy and reaches
Binance, which returns `-2015 Rejected API key`. The bot then
crashes at first market-data call, well after startup, with an error
that does not point at the env var.

### Structural risk — `binance` + `binance_rest` lockstep

The current `Settings` has two fields:
`binance: BinanceClientConfig` and
`binance_rest: BinanceRestClientConfig`. They are not the same type
(`BinanceRestClientConfig` is a subclass that adds the rate-limit,
retry, and circuit-breaker configs). `Runner.switch_mode` mutates
both in lockstep today
(`runner.py:440-441`):

```python
self.config.binance.testnet = testnet
self.config.binance_rest.testnet = testnet
```

Any future change that forgets one of the two lines, or that
restarts the runner with a slightly different YAML, leaves REST and
WebSocket disagreeing on the active mode, sdk, or credentials. The
class of bug is structural, not local.

---

## Decision

### 1. Collapse `Settings.binance` and `Settings.binance_rest` into one config.

`BinanceClientConfig` becomes the only config. It absorbs the
`rate_limit_config`, `retry_config`, and `circuit_breaker_config`
fields previously held by `BinanceRestClientConfig`. The
`BinanceRestClientConfig` subclass becomes a back-compat alias
(`pass`) so the name still imports for the dozen `scripts/`
ad-hoc tools that reference it. `Settings.binance_rest` is
deleted. `Settings` itself gains `env_nested_delimiter = "__"`
in its `Config` so the existing per-field `env_prefix = "binance_"`
plus the new delimiter turn the canonical
`BINANCE_TESTNET_API_KEY` (top-level) and
`BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE` (nested) forms into
the only recognised shape.

**Clean break:** the old field is gone. There is no alias. Every
call site in the production code (`runner.py`,
`scripts/run_simulation.py`, `scripts/compute_pca_statistics.py`)
moves to `config.binance`. The two unit-test wiring files
(`test_runner_market_collector_wiring.py`,
`test_runner_position_reconciler_wiring.py`) drop the
`runner.config.binance_rest = MagicMock()` line. The four
integration test files (`test_binance_client_circuit_breaker.py`,
`test_binance_client_errors.py`, `test_execution_engine_set_leverage.py`,
plus the integration conftest) need no change because they use
`BinanceRestClientConfig`, which is now an alias.

### 2. Reject empty and `your_*` placeholder credentials at `BinanceClient.__init__`.

The truthiness check is replaced with a small
`_is_placeholder_api_secret(value)` helper that returns `True` for
empty strings or anything starting with `your_` (case-insensitive,
after `.strip()`). The error message in `__init__` is rewritten
to point at the env vars the operator actually needs to set, citing
this ADR. The check is symmetrical: both `api_key` and `api_secret`
must be real.

### 3. `Runner.switch_mode` is lock-guarded, same-value-idempotent, and concurrent-different-value raises `RunnerBusy`.

- A new `Mode` enum (`Mode.TESTNET`, `Mode.LIVE`) lives at
  module scope in `src/runner.py`. It exposes a `.testnet: bool`
  property for the WS URL builder and for back-compat reads in
  `telegram_bot/handlers.py`. The runner gains
  `self.mode: Mode = Mode.from_testnet(config.binance.testnet)`
  in `__init__` and a `self._mode_lock: asyncio.Lock`.
- `switch_mode(testnet)`:
  1. Computes `new_mode = Mode.from_testnet(testnet)`.
  2. If `self.mode is new_mode`, returns `True` immediately
     (same-value idempotency, no lock taken, no `await`).
  3. If `self._mode_lock.locked()`, raises
     `RunnerBusy` immediately (concurrent different-value).
  4. `async with self._mode_lock:` — re-checks `self.mode`
     inside the lock (a same-value call may have raced us), then
     runs the existing preflight (active-position check) and
     swap logic, and finally sets `self.mode = new_mode`.
- `RunnerBusy` is exported from `src/runner.py`. The Telegram
  `/mode` handler catches it and reports a clean
  "switch in progress" message.

The four read sites in `telegram_bot/handlers.py` (lines 240, 550,
564, 580) switch from `runner.config.binance.testnet` to
`runner.mode.testnet`.

### 4. Canonical env-var naming is `BINANCE_<FIELD>` (top-level) / `BINANCE_<NESTED>__<FIELD>` (nested), and a clean break is taken.

Every `.env*` template, every entry in `docker-compose.prod.yml`,
the global test fixture in `tests/conftest.py`, and the
integration conftest switch to the canonical form
(`BINANCE_TESTNET_API_KEY`, `BINANCE_LIVE_API_SECRET`, …). The
legacy `BINANCE_API_KEY`, `BINANCE_SECRET_KEY`,
`BINANCE_API_SECRET`, `BINANCE_USE_TESTNET` shapes are removed
from the templates. Note that the existing
`BINANCE_TESTNET_API_KEY` / `BINANCE_LIVE_API_KEY` / etc. names
that ship in `docker-compose.prod.yml` *are* the canonical form
(they were just being silently ignored before, because the parent
`Settings` was missing the `env_nested_delimiter`); they continue
to bind correctly after the fix. There are no aliases and no
deprecation window for the deleted names.

A comment block is added to `.env.template` documenting the
nested-delimiter convention (`BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE=1200`)
so future contributors do not re-introduce the inconsistency.

---

## Rationale

### Why full scope, not a minimal env-var fix

A minimal fix would add `env_nested_delimiter = "__"` to `Settings.Config`
and call it done. That fixes Defect 1 but leaves the rest. The
`binance` / `binance_rest` lockstep (Defect 5) is a structural
time bomb: every future `switch_mode` change has to remember to
update both. The `_off` suffix (Defect 3) is misleading to readers.
The placeholder guard (Defect 4) loses money on the first
production-mode deploy where someone copies `.env.template` instead
of a real `.env`. All four are independent and all four are cheap
to fix together; doing them separately costs more sessions and
creates more merge-conflict surface.

### Why a clean env-var break

Aliases for old names would preserve "ease of migration" but at
the cost of leaving four different naming conventions alive in
docs, templates, and CI. The audit was triggered by exactly that
confusion. A clean break is the only way to converge on a single
source of truth.

### Why an enum instead of a bool

A bool `runner.is_testnet` is the smallest possible change but it
fights the UI: the Telegram keyboard already names the two modes
("Testnet" / "Live"). `Mode.TESTNET` / `Mode.LIVE` reads naturally
in handlers, has a `.db_suffix` property used by `switch_mode` to
build the per-mode database name, and gives the runner one
canonical state object whose lifecycle is the lifecycle of the
mode switch. The `.testnet: bool` property is preserved on the
enum so the WS URL builder and old call sites still work.

### Why `RunnerBusy` instead of silently queueing

A second `/mode` command while the first is still in flight is a
UX mistake. The user pressed the button twice, or two operators
hit it within the 1–3 seconds a mode switch takes. Silently
queueing the second call would leave the keyboard showing the
old mode while the system flips underneath it; the operator
would assume the first press failed and keep pressing.
`RunnerBusy` says "I heard you, the system is busy, try again in
a moment" and the handler turns that into a clean Telegram
message. The lock is never held long enough to be a real
throughput concern.

### Why the `_is_placeholder_api_secret` helper, not a regex

A regex would have to enumerate every plausible placeholder
shape (`your_*`, `placeholder*`, `xxxxx*`, `<api_key>`, …) and
would still miss the next one. The `your_*` prefix is the shape
used by `.env.template` and every template generated from it
(both staging and production start from a copy of `.env.template`).
The strip + lower makes it robust to trailing whitespace and case.
The helper is one place to change if the placeholder convention
ever changes.

---

## Scope

In scope of this ADR:

- The `Settings.binance` collapse (Decision 1).
- The `env_nested_delimiter = "__"` on `Settings.Config` and
  `BinanceClientConfig.Config`.
- The back-compat `BinanceRestClientConfig` alias.
- The placeholder guard in `BinanceClient.__init__` (Decision 2).
- The `Mode` enum, `Runner._mode_lock`, `Runner.mode`,
  `RunnerBusy`, and the new `switch_mode` body (Decision 3).
- The `runner.mode.testnet` read in `telegram_bot/handlers.py`.
- The env-var naming in `.env.template` is rewritten to the
  canonical form (`BINANCE_TESTNET_API_KEY`,
  `BINANCE_LIVE_API_SECRET`, `BINANCE_TESTNET`, `BINANCE_SDK` for
  top-level fields; `BINANCE_RATE_LIMIT_CONFIG__LIMIT_PER_MINUTE`
  for nested ones), in `.env.template`,
  `.env.staging.tmpl`, `.env.production.tmpl`,
  `docker-compose.prod.yml`, `tests/conftest.py`, and
  `tests/integration/conftest.py` (Decision 4).
- The deletion of `BinanceClient.set_testnet`,
  `init_binance_rest_client`, `init_binance_ws_client`,
  the global `_binance_rest_client` / `_binance_ws_client`,
  `BinanceWebSocketClientOff`, and `binance_ws_client_off.py`.
- The git rename of `binance_ws_client_off.py` →
  `binance_ws_client.py` and the class rename
  `BinanceWebSocketClient` (no alias).

Out of scope (future ADRs may cover):

- Changing the credential rotation policy.
- A new `BinanceClient` that supports per-call credentials
  (today, the credentials are pinned at construction time).
- Auto-rebuilding the AsyncClient on key rotation; today the
  bot must be restarted to pick up new keys.
- Switching to a secret manager (AWS Secrets Manager, HashiCorp
  Vault) at runtime.

---

## Alternatives Considered

| Approach | Why Not Chosen |
|---|---|
| **Minimal fix: add `env_nested_delimiter` only** | Fixes Defect 1; leaves 2, 3, 4, 5. The structural risk (`binance` + `binance_rest` lockstep) is the most likely source of a future production bug, and a minimal fix would re-open TRACKER later. |
| **Two fields kept, but both subclasses of a shared base** | Adds a class hierarchy to defend against a discipline problem. The discipline is still required; the lockstep is still a foot-gun. |
| **Alias the old env-var names** (e.g. `BINANCE_API_KEY` → `BINANCE_TESTNET_API_KEY`) | Preserves "ease of migration" but defeats the purpose of the audit, which was to remove the four competing conventions. A clean break is the only way to converge. |
| **`runner.is_testnet: bool` instead of `runner.mode: Mode`** | Smallest diff. Fights the UI (Telegram mode label is a name, not a bool), and the enum's `.db_suffix` property is what `switch_mode` uses to build the per-mode database name — that helper has to live somewhere. |
| **Queue a second `switch_mode` call silently** | Operator confusion: the keyboard shows the old mode while the system flips. `RunnerBusy` is the safer default. |
| **Generic placeholder regex** (`(your\|placeholder\|xxxx\|\<).*`) | Fragile and over-engineered. The `your_*` prefix is the only shape that appears in our templates; the helper makes that one convention explicit. |
| **Pydantic `Field(..., regex=...)` to reject placeholders at config-load time** | Possible, but the failure mode then surfaces at `Settings()` construction (deep in the boot path) rather than at `BinanceClient()` (which is the more useful location — the operator sees exactly which client cannot start). The current placement also keeps the rule close to the credential use. |

---

## Consequences

### Positive

- The env-var path works: a copy of `.env.template` with real
  credentials now boots, where today it silently fails.
- There is one canonical env-var convention, not four. New
  contributors do not have to guess which one is right.
- The `binance` / `binance_rest` structural risk is gone. There
  is no longer a way for a future change to leave REST and
  WebSocket disagreeing on mode.
- The `_off` suffix and the unused `set_testnet` are deleted, so
  the reader can trust that what they see in the code is what
  runs.
- A mode switch while one is already in flight now reports a
  clean error instead of corrupting shared component state.
- Placeholder credentials fail at the most useful location
  (`BinanceClient.__init__`) with an error message that points
  at the env vars to fix.

### Negative / Risks

- **Operators who set the old env-var names will see silent
  failures** until they update their `.env`. Mitigation: a
  comment block in `.env.template` documenting the
  `BINANCE_<FIELD>` / `BINANCE_<NESTED>__<FIELD>` convention, and a one-line warning in the
  `CHANGELOG` / release notes when this lands.
- **The placeholder guard breaks a few ad-hoc scripts in
  `scripts/`** that build a `BinanceRestClientConfig()` with no
  credentials to probe the Binance exchange info endpoint. They
  already get a `ValueError`, but the message changes and some
  callers may swallow it. Mitigation: the new message is
  explicit about which env vars to set.
- **`RunnerBusy` is a new exception type.** Any external caller
  of `Runner.switch_mode` (none today in production code, but
  the ad-hoc scripts are a possibility) must catch it. The
  exception type is exported from `src/runner.py` and named
  clearly.
- **Concurrent same-value calls are no-ops** under the new
  contract. If any caller relied on `switch_mode` to perform
  side effects on a no-op (e.g. re-emit a status message), that
  caller will silently break. No such caller exists in the
  current codebase.
- **Back-compat `BinanceRestClientConfig` alias.** Keeping the
  alias is the conservative choice (the ad-hoc scripts in
  `scripts/` continue to work) but means the old name lingers
  in import statements. Mitigation: a docstring on the alias
  explicitly points at `BinanceClientConfig` and explains the
  why.

---

## References

- `src/infra/exchange/binance_client.py` — `BinanceClientConfig`
  (now unified), the placeholder guard, the deleted
  `set_testnet`, the deleted `BinanceRestClientConfig`
  subclass-as-alias.
- `src/utils/config.py` — `Settings.binance` (only); the new
  `env_nested_delimiter = "__"`.
- `src/runner.py` — `Mode` enum, `RunnerBusy`, `Runner._mode_lock`,
  `Runner.mode`, the rewritten `switch_mode`.
- `src/telegram_bot/handlers.py` — `runner.mode.testnet` reads
  in `handle_menu`, `handle_back_button`, `handle_mode_status`,
  `handle_switch_mode`.
- `src/infra/exchange/binance_ws_client.py` — renamed from
  `binance_ws_client_off.py`; class renamed to
  `BinanceWebSocketClient`.
- `src/infra/exchange/__init__.py` — exports the renamed class,
  no longer exports `BinanceWebSocketClientOff`, deletes the
  global `_binance_rest_client` / `_binance_ws_client` and
  their init/get helpers.
- `.env.template`, `.env.staging.tmpl`, `.env.production.tmpl`,
  `docker-compose.prod.yml`, `tests/conftest.py`,
  `tests/integration/conftest.py` — the env-var rename.
- `docs/scope.md` § Switching Modes — the configuration contract
  anchored in scope.
- `docs/TRACKER.md` T-019 — task breakdown, 6 sub-tasks
  T-019a–f.
- `docs/HANDOFF.md` — Risks & Unknowns entries for the env-var
  clean break, the `set_testnet` deletion, and the
  `binance_rest` deletion.
- `docs/design.md` — § 2.3 (Execution Engine) for the placeholder
  guard, § 3.1 (Market Data Collector) for the WS-client rename,
  § 9 (Runner) for `switch_mode`.
