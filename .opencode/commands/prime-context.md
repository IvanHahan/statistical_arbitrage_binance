Load all relevant project context and produce a startup brief for the current session.

Usage: /prime-context

No arguments. Always runs against the current working tree. This is the "read" phase of the methodology session loop (methodology.md §3) — produce the brief, then stop; the Opening Brief (methodology.md §12) is the next step once the active task is known.

## Read in this order

1. **`CLAUDE.md`** — per-project orientation: source layout, Make commands, conventions, skills pointer.
2. **`docs/HANDOFF.md`** — last session's state. Use the canonical 8-section schema from methodology.md §4 (Context Snapshot, Active Task(s), Decisions Made, Changes Since Last Session, Validation & Evidence, Risks & Unknowns, Next Steps, Status Summary).
3. **`docs/TRACKER.md`** — active tasks, status glyphs (⚪/🔵/✅/⚠️), acceptance criteria, evidence links.
4. **`docs/SCOPE.md`** — what is in/out, SLOs, milestones.
5. **`docs/DESIGN.md`** — architecture, data model, flows, technical decisions. Skim; deep-dive the sections that touch the active task.
6. **`docs/todo.md`** — per-session work plan (≤3 tasks). Read only if it exists; this project normally keeps the plan inline in `docs/HANDOFF.md` → Active Task(s) per CLAUDE.md, but pick it up if a session created one.
7. **`docs/adrs/adr-NNN-*.md`** — list them; read the ones relevant to the active task. ADRs are binding — surface drift, don't code around it.

Skills that auto-load on demand (do not invoke manually; just be aware they exist):

- `methodology` — process gates (DoD, handoff schema, PR checklist) AND templates for SCOPE/DESIGN/TRACKER/HANDOFF/todo files.
- `spec-first-development` — keeps work anchored to SCOPE/DESIGN/TRACKER.
- `dev-guidelines` — pre-implementation: classify, branch, green test baseline.
- `git-workflow` — git mechanics: branches, worktrees, parallel subagent fan-out, commits, rebase/merge, force-push safety, cleanup, tags. Always confirm with the user before committing, pushing, or merging.

Use only `read` / `glob` / `grep` / `list`. Do not run `git`, do not modify anything, do not delegate to subagents.

## Produce a startup brief with these sections

### Project snapshot
- 2–3 sentences: statistical arbitrage + trend-following on Binance (futures/spot); event-driven Python 3.11 service, Redis Streams event bus, async-first I/O, stateful Position Manager, Telegram bot as operator interface.

### Current focus
- Active task(s) from `docs/TRACKER.md` — T-###, title, status glyph + %, owner, acceptance criteria.
- Just-finished: most recent items from `docs/HANDOFF.md` → Changes Since Last Session / Decisions Made.
- Next planned: top items from `docs/HANDOFF.md` → Next Steps.

### Scope guardrails
- In-scope areas, briefly, from `docs/SCOPE.md` (pair/multivariate/trend strategies, pair discovery, execution, position management, risk, Telegram ops).
- Out-of-scope areas from `docs/SCOPE.md`. Flag anything the user is likely to confuse.

### Conventions to apply
- 4–6 bullets pulled from `CLAUDE.md` → Conventions: Python 3.11 + type hints, async-first I/O, `black` + `isort` + `flake8` + `mypy`, pytest markers (unit/integration/slow/redis/asyncio), Alembic migrations, secrets in `.env`.

### Open threads
- `docs/HANDOFF.md` → Risks & Unknowns (each with owner + review date).
- `docs/TRACKER.md` blocked tasks (⚠️) with unblock owner and target date.
- Any "Notes" or blockers attached to the active task.

### Suggested first action
- One sentence: the most useful next step given the active task's acceptance criteria and the top item in `docs/HANDOFF.md` → Next Steps. Phrase it as a concrete first move (e.g., "resume T-### on the current branch, starting with <step>"). If nothing is active, say so and ask which TRACKER task to pick up.

Keep the entire brief skimmable — bullets over prose, file references as `path:line`. After producing the brief, stop and wait for the user. Do not render an Opening Brief here; that is the model's next step once the active task is known.
