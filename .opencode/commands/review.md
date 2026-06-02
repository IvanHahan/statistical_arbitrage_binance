Run a high-level architectural code review via the `reviewer` subagent.

Usage: /review $ARGUMENTS

If $ARGUMENTS is empty, review uncommitted changes (`git diff` + `git diff --staged`).
If $ARGUMENTS is a file path, review that specific file.
If $ARGUMENTS is a branch name (e.g. `main`, `development`), review changes vs that branch.
If $ARGUMENTS is a PR number, review the PR's diff.

Delegate to the `reviewer` subagent with the resolved diff or file scope. Do not edit code or run commands yourself.

Focus the review on:
1. **Layering & boundaries** — business logic in `app/services/`, not routers; transport concerns out of domain code.
2. **SOLID & design quality** — single responsibility, open/closed, appropriate use of patterns; no god modules.
3. **Coupling / cohesion** — modules that change together for unrelated reasons; leaky abstractions.
4. **Error handling & contracts** — consistent exception types, no swallowed errors, contracts match `openapi/openapi.yaml`.
5. **Configuration** — env vars via `AppConfig` only; no `os.environ`/`os.getenv` outside the config layer; no hardcoded secrets.
6. **Async model** — no `asyncio.run()` in async context; concurrent work uses `asyncio.gather` / `TaskGroup`; no blocking I/O in async paths.
7. **Persistence** — N+1 queries, transactions across I/O, repository/service boundaries.
8. **Testability & observability** — can the unit be tested in isolation? Structured logging at the right level?
9. **Security (architectural)** — trust boundaries, authn/authz, injection surfaces.
10. **Project scope** — `screen_naming/` is the active CLI; `app/` is the FastAPI service. Flag cross-scope coupling.

Respect existing conventions in `AGENTS.md` and `docs/DESIGN.md`. Report findings as: 🔥 Blocking, 💡 Advisory, ✅ Strengths.
