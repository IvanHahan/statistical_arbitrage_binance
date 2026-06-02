Load all relevant project context and produce a startup brief for the current session.

Usage: /prime-context

No arguments. Always runs against the current working tree (the `.worktrees/*/` directories are separate checkouts — do not load their copies).

## Read in this order

1. **`AGENTS.md`** — agent operating manual, code style, test patterns, scope boundaries.
2. **`docs/DESIGN.md`** — project spec, structure, architecture, CLI commands.
3. **`docs/SCOPE.md`** — what is in scope vs out of scope for this codebase.
4. **`docs/TRACKER.md`** — current task status, in-progress items, blockers.
5. **`handoff.md`** (root) — most recent session handoff with state, decisions, and next steps.
6. **`.config/agents/memory/current.jsonl`** — past decisions, patterns, failures (read only if the file exists).
7. **`.config/agents/ARCHITECTURE.md`** — agent architecture and prompts (read only if the file exists).
8. **`functionalities/method/currentIssues.md`** — known issues, if present.

Use only `read` / `glob` / `grep` / `list`. Do not run `git`, do not modify anything, do not delegate to subagents.

## Produce a startup brief with these sections

### Project snapshot
- 2–3 sentences: what this repo is (CLI tool vs FastAPI service, key dependencies, primary workflow).

### Current focus
- Active task(s) from `docs/TRACKER.md` — title, status, owner, link if any.
- What was just finished (from `handoff.md`).

### Scope guardrails
- In-scope areas (briefly).
- Out-of-scope areas — flag anything the user is likely to confuse (e.g. `screen_naming/` is the active CLI; `app/` is the FastAPI service; mixing changes across them is restricted).

### Conventions to apply
- 4–6 bullets pulled from `AGENTS.md`: Python style, async rules, error model, test conventions, file layout, security baseline.

### Open threads
- Unresolved questions, blockers, or TODOs from `handoff.md` / `TRACKER.md` / `currentIssues.md`.

### Memory highlights (only if `.config/agents/memory/current.jsonl` exists)
- 3–5 most recent entries: decision, pattern, or failure the agent should remember this session.

### Suggested first action
- One sentence: the most useful next step given the current state (e.g. "resume task T-018 in `.worktrees/T-018/`" or "ask the user which task to pick up").

Keep the entire brief skimmable — bullets over prose, file references as `path:line`. After producing the brief, stop and wait for the user.
