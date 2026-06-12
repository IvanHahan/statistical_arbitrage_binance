# todo.md

**Session Date:** 2026-06-12 (continued)
**Time Budget:** rest of day; ≤1-day slice per sub-task per methodology §2/§3
**Session Goal:** Land T-021 planning slice (ADR-007 + TRACKER + DESIGN + HANDOFF); no code changes this session. Pickup next session ships T-021a–d in 4 commits on `refactor/t-021-telegram-notify-stream`. T-020 PR is still the carry-over deliverable from the previous session.

---

## Active Tasks for This Session

### T-021 — [refactor] Outbound operator notifications via `telegram:notify` Redis Stream (PLANNING ONLY, this session)

**From tracker.md:** full spec is in `docs/TRACKER.md` T-021 entry; ADR-007 binds the architectural decision; this todo is the per-sub-task order and acceptance checklist for the implementation.

**Sub-task order for next session (per ≤1-day-slice rule):**

1. **T-021a — Stream key + Pydantic model + listener mixin + `publish_alert` helper** (additive, safe; commit 1; no PR-worthy change yet)
   - `src/streams/listeners.py`: add `StreamKey.TELEGRAM_NOTIFY = "telegram:notify"` + `TelegramNotificationListener` mixin (mirrors `TradeSignalListener` / `ExecutedTradesListener`)
   - `src/domain.py`: add `TelegramNotification(BaseModel)` with `text: str` and `level: Literal["info","warning","error"] = "info"`
   - `src/utils/alerts.py` (new): `async def publish_alert(publisher, text, level="info")` — one-line wrapper around `publisher.publish(StreamKey.TELEGRAM_NOTIFY, {"data": TelegramNotification(text=text, level=level).model_dump_json()})`
   - `tests/unit/test_publish_alert.py` (new): round-trip test asserting the published payload shape
2. **T-021b — Telegram bot consumer wiring** (additive, safe; commit 2; no PR-worthy change yet)
   - `src/telegram_bot/bot.py::_setup_consumer`: register a second `register_callback(StreamKey.TELEGRAM_NOTIFY, self.on_telegram_notification, parser=lambda data: TelegramNotification(**json.loads(data["data"])))` alongside the existing `TRADES_STREAM` registration
   - `src/telegram_bot/bot.py::on_telegram_notification(notification)`: send `notification.text` via `self.bot.send_message(chat_id=self.config.chat_id, ...)`; swallow transport errors with the existing `logger.debug(...)` pattern
   - `tests/unit/test_telegram_bot_consumer.py` (new): wiring test asserting the bot's `_setup_consumer` registers a callback on `StreamKey.TELEGRAM_NOTIFY` with the right parser
3. **T-021c — Delete the three `_notify_telegram` helpers; replace the three call sites with `publish_alert`** (breaking, **PR-worthy**; commit 3)
   - `src/trade_manager.py`: delete `_notify_telegram` (lines 423-433); replace the one call site (in `_notify_execution_failure`, line 421) with `await publish_alert(self.publisher, msg, level="error")`
   - `src/pair_discovery/job.py`: delete `_notify_telegram` (lines 256-266); replace the call sites with `await publish_alert(self.publisher, msg, level="info"|"warning")`
   - `src/position_reconciler/job.py`: delete `_notify_telegram` (lines 246-263); replace the call sites similarly
   - Update the three pre-existing test files (`tests/unit/test_trade_manager.py`, `tests/unit/test_pair_discovery.py`, `tests/integration/test_position_reconciler_integration.py`) to the publisher-capture style — assert on the published `TelegramNotification` payload instead of mocking `trading_bot.bot.send_message`
   - Pre-flight: `rg "from src\.telegram_bot\.bot import" --type=py` should return exactly one match in `src/` after this sub-task (`main.py:13`)
4. **T-021d — Validation + docs** (commit 4; merge commit on green)
   - `make lint && make type-check && make test-unit && make test-integration` all green
   - Coverage ≥80 % on changed lines (SCOPE SLO)
   - DESIGN § 6 stream table row already added this session (planning); HANDOFF/TRACKER refresh post-merge
   - Pre-flight greps: `rg "_notify_telegram" --type=py` empty in `src/`; `rg "from src\.telegram_bot\.bot import" --type=py` returns the single `main.py` match

**Acceptance (full criteria; from TRACKER.md T-021):**
- `StreamKey.TELEGRAM_NOTIFY = "telegram:notify"` defined in `src/streams/listeners.py`
- `TelegramNotification` Pydantic model in `src/domain.py` with `text` and `level`
- `TelegramNotificationListener` mixin in `src/streams/listeners.py`
- `src/utils/alerts.py::publish_alert(publisher, text, level="info")` helper
- `TelegramBot._setup_consumer` registers the new callback
- `TelegramBot.on_telegram_notification` is the only place that calls `self.bot.send_message(...)` for alerts
- Three `_notify_telegram` methods deleted; three call sites replaced with `publish_alert`
- Three lazy `from src.telegram_bot.bot import trading_bot` imports gone; pre-flight `rg "from src\.telegram_bot\.bot import"` returns exactly one match (`main.py:13`)
- New unit tests: `test_publish_alert.py` round-trip; `test_telegram_bot_consumer.py` wiring; 3 test files updated to publisher-capture style
- `make lint && make type-check && make test-unit && make test-integration` all green
- Coverage ≥80 % on changed lines
- `docs/design.md` § 6 row already added (this planning slice); TRACKER / HANDOFF updated post-merge

**Session-specific notes:**
- T-021a and T-021b are additive and safe (no call-site changes); can be committed without PR review.
- T-021c is the breaking sub-task; this is the PR-worthy commit.
- T-021d is the merge commit on green.
- Branch: `refactor/t-021-telegram-notify-stream` (TBD; cut from `main` after T-020 PR is merged to avoid `src/runner.py` conflict risk on the test side).
- Independent of T-019 and T-020. T-019 is ✅ (PR #56 merged). T-020 is at 🔵 95 % (T-020f pending). T-020's switch_mode rewrite touches `src/runner.py`; T-021 does not touch `src/runner.py` at all, so the two PRs can be in flight simultaneously.
- Risk: the new `StreamKey.TELEGRAM_NOTIFY` constant is added in T-021a; if a future contributor races a `TelegramBot` change between T-021b and T-021c, the callback is registered but no producer publishes yet. Low risk; the testnet stream is empty until T-021c ships the first producer.

**Expected progress this session (this planning slice, already done):**
- ✅ ADR-007 created at `docs/adrs/adr-007-telegram-notify-stream.md` (~330 LOC, binding per methodology §14)
- ✅ TRACKER v1.15 — T-021 added to Active Tasks (4 sub-tasks T-021a–d); T-022/023/024 added to Backlog
- ✅ DESIGN § 0 Decision Log gains ADR-007 row; § 6 stream table gains `telegram:notify` row; DESIGN bumped to v2.7
- ✅ HANDOFF refreshed per §4 schema — new Active Task entry (T-021 at ⚪ 0 %), 4 new Decisions Made entries (ADR-007 binding, swallow moves to consumer, T-022/023/024 non-binding, level-is-metadata), 4 new Risks & Unknowns entries (reorder, level metadata, T-022/023/024 evidence, T-024 Path A vs B), Next Steps reprioritised with T-021 at the top, Status Summary gains T-021 row
- ⏸ No code changes yet. Branch cut, T-021a/b/c/d commits, and PR push happen in the next session.

---

## Session Priorities

**Must complete (P0):**
- T-021 planning slice: ADR-007 + TRACKER + DESIGN + HANDOFF refreshed per methodology §4/§14. **Status: ✅ done this session.**

**Should complete next session (P1):**
- T-021a (stream key + Pydantic model + listener mixin + `publish_alert` helper). **Time-box: 30 min.**
- T-021b (bot consumer wiring). **Time-box: 30 min.**

**Could complete next session (P2):**
- T-021c (delete 3 `_notify_telegram` helpers, replace 3 call sites, update 3 test files). **Time-box: 60 min.**

**Could complete if time (P3):**
- T-021d (validation + docs + PR push). **Time-box: 45 min.**

**Anti-patterns to avoid (per methodology §11):**
- ❌ Bundling T-021a + b + c into one commit (mixed scope; per git-workflow skill: "Mixing refactor + feature in the same commit").
- ❌ Skipping the wiring test for T-021b "because it's just `register_callback`" — it's the test that catches a future regression where someone drops the new callback.
- ❌ Putting the best-effort `try/except: logger.debug(...)` swallow back in the producers after T-021c — that contradicts ADR-007 § Decision 2.
- ❌ Editing ADR-007 mid-implementation to back-rationalize a code change (methodology §14 violation; if a design decision needs to change, write a new ADR that supersedes).
- ❌ Opening the PR before T-021c lands — T-021a and T-021b are additive; the breaking change is in T-021c.

---

## Context for This Session

**What happened last session (T-020 close-out + planning):**
- T-020 implementation slice shipped (T-020a–e code-complete; T-020f validation + docs done in this session too). Branch `infra/t-020-two-stack-testnet-live` carries 3 commits (planning + T-020a+b+c+e + T-020d) on top of `origin/main` at `2c0c97f`. PR is the only remaining gate.
- T-019 PR #56 already merged to `main` (`2c0c97f`); T-019 is ✅.
- 580/580 unit tests pass; 1 pre-existing test failure (`test_consumer_group_isolation`) is unrelated to T-020.

**What this session's audit surfaced:**
- 2026-06-12 audit (run alongside the T-020 close-out) found four structural issues orthogonal to T-020. T-021 binds the fix for finding 1 (the duplicated `_notify_telegram` direct calls); T-022/023/024 are non-binding cleanup for findings 2-4. See TRACKER T-021 / T-022 / T-023 / T-024 for the full entries.

**Current blockers/dependencies:**
- None for T-021. T-022/023/024 are follow-up cleanup tasks.

**Environment notes:**
- Local docker daemon assumed running; Redis is **not** running in this dev environment (the pre-existing `test_consumer_group_isolation` failure is the symptom).
- Branch state: T-021 planning slice is on `main` via the docs updates; no code branch yet.
- `tests/conftest.py:31-40` currently sets `DATABASE_HOST=localhost` + `DATABASE_NAME=test_trading_db` + `BINANCE_TESTNET=true`. No change needed for T-021.

---

## Success Criteria for This Session

By end of session, we should have:
- [x] ADR-007 created at `docs/adrs/adr-007-telegram-notify-stream.md` (binding per methodology §14)
- [x] TRACKER v1.15 with T-021 in Active Tasks (4 sub-tasks), T-022/023/024 in Backlog
- [x] DESIGN § 0 Decision Log + § 6 stream table updated; DESIGN bumped to v2.7
- [x] HANDOFF refreshed per methodology §4 (Active Task, Decisions Made, Risks, Next Steps, Status Summary)

If we don't complete everything:
- N/A — the planning slice is the session's deliverable and is complete.

---

## Time Boxing

**Estimated breakdown (for next session's implementation slice):**
- T-021a (stream key + Pydantic model + listener mixin + helper): ~30 min
- T-021b (bot consumer wiring): ~30 min
- T-021c (delete 3 helpers + replace 3 call sites + update 3 test files): ~60 min
- T-021d (validation + docs + PR push): ~45 min
- Buffer for cross-doc consistency + commit/push: ~30 min
- **Total:** ~195 min (~3.25 hours). Realistic in a single session.

---

## Notes & Reminders

**Before starting (this session, done):**
- [x] Read HANDOFF, TRACKER, ADR-006, todo, design §6 stream table, src/streams/listeners.py, src/telegram_bot/bot.py, src/trade_manager.py, src/pair_discovery/job.py, src/position_reconciler/job.py
- [x] Confirmed T-019 PR #56 is merged on `main` (`2c0c97f`)
- [x] Confirmed T-020 branch is at `c375de2` + `64407a4` + `64a5b6c` (3 commits) on top of `origin/main`; PR push is the only remaining gate
- [x] Confirmed the four audit findings (3 lazy `_notify_telegram` direct calls + 1 keyboards import + 1 event_bus dead package + 1 symbol_registry gap)

**During session (this session, done):**
- [x] ADR-007 written: binding, immutable per methodology §14, captures the `telegram:notify` stream + `TelegramNotification` model + listener mixin + `publish_alert` helper + single-consumer pattern + deletion of the 3 helpers + reorder risk accepted + rejected Notifier-injection / pub-sub / stream-consolidation alternatives
- [x] TRACKER T-021 added (Active, ⚪ 0%) with 4 sub-tasks T-021a–d; T-022/023/024 added (Backlog, ⚪ 0%)
- [x] DESIGN Decision Log + § 6 stream table + version bump
- [x] HANDOFF refresh per §4 schema

**After session (this session, done):**
- [x] Planning slice committed (in-memory only; no branch)
- [x] No PR push this session (T-021 is a planning slice; no code changes)
- [x] No git operations needed this session

---

## Relationship to Other Documents

- **tracker.md** — T-021 status (⚪ 0%), sub-tasks a–d, v1.15 changelog row; T-022/023/024 in Backlog
- **handoff.md** — Active Task = T-021, Decisions Made cites ADR-007, Risks has 4 new entries, Next Steps reprioritised, Status Summary gains T-021 row
- **design.md** — § 0 Decision Log gains ADR-007 row; § 6 stream table gains `telegram:notify` row; version bumped to v2.7
- **adrs/adr-007-telegram-notify-stream.md** — Binding ADR (methodology §14)
- **methodology §3, §4, §5, §6, §14** — session protocol, handoff schema, task format, DoD gates, ADRs

---

## Changelog

| Date       | Version | Changes                                                                                                          | Author |
|------------|---------|-------------------------------------------------------------------------------------------------------------------|--------|
| 2026-06-12 | 1.0     | Initial todo.md for T-020 planning slice (committed in `c375de2`)                                                | Dev    |
| 2026-06-12 | 1.1     | Implementation-session todo: T-020a → b → c → d → e → f                                                          | Dev    |
| 2026-06-12 | 1.2     | T-021 planning slice todo: ADR-007 + TRACKER T-021/022/023/024 + DESIGN §6 + HANDOFF refreshed; no code this session, T-021 implementation is next session | Dev    |
