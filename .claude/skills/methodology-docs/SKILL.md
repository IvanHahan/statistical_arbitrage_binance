---
name: methodology-docs
description: Use when creating, writing, or updating the project's methodology documents — scope.md, design.md, tracker.md, todo.md, or handoff.md. Bundles the canonical templates for each. Trigger phrases include "write handoff", "close out session", "update tracker", "add a task", "create scope.md", "start session todo", "document the design", "Opening Brief", "Closing Report", or "ADR". Use ONLY for authoring or editing these docs; for following them during implementation, the spec-first-development skill applies instead.
---

# Methodology docs

This skill is the authoring side of the AI-Assisted Implementation Methodology. The SSOT lives in `methodology.md` and is loaded by the sibling `methodology` skill — read it there for the gates and schemas. This skill bundles the templates for every doc type in `templates/`. Do not restate gates here; link to specific sections instead (e.g., "per methodology.md §4").

## Pick the right template

| You're writing / updating       | Read                                  | Output path     |
| ------------------------------- | ------------------------------------- | --------------- |
| Project scope, goals, SLOs      | `templates/scope_template.md`         | `docs/scope.md` |
| Architecture, ADRs, conventions | `templates/design_template.md`        | `docs/design.md` |
| Task list, acceptance, status   | `templates/tracker_template.md`       | `docs/tracker.md` |
| Per-session work plan           | `templates/todo_template.md`          | `docs/todo.md` |
| Session close / continuity      | `templates/handoff_template.md`       | `docs/handoff.md` |

Read the template before writing. Each one carries instructions, conventions, and examples that are tedious to reconstruct.

## Hard rules per doc

**handoff.md** — Must use the 8 exact headings from methodology.md §4 (Context Snapshot, Active Task(s), Decisions Made, Changes Since Last Session, Validation & Evidence, Risks & Unknowns, Next Steps, Status Summary). No custom sections, no reordering. Status Summary uses one glyph: ⚪ / 🔵 / ✅ / ⚠️ plus a percent.

**tracker.md** — Every task has: ID (`T-###`), owner, status glyph + %, dates, scope link, design link, objective acceptance criteria, evidence, dependencies. Task numbers are sequential and never reused. Acceptance criteria must be testable (no "improve performance" — use "P95 latency <200ms on benchmark X").

**todo.md** — Per-session only. Maximum 3 tasks (1 is best). Subset of tracker.md, not a replacement. Create fresh each session; after the session, progress flows back into tracker.md and a new todo.md is built for next time.

**scope.md** — Living doc. Update the changelog table on every material change. Out-of-scope items are as important as in-scope items — list both.

**design.md** — Living doc. Architectural decisions go in the ADR log (§8 of the template) as numbered `ADR-XXX` entries. For decisions that need more than an inline entry, create a dedicated file at `docs/adrs/adr-NNN-<slug>.md` and reference it from §8. ADRs are immutable once accepted; supersede them with a new ADR rather than editing.

## Workflow notes

- New project: start with scope.md, then design.md, then tracker.md (seed with M1 tasks). todo.md and handoff.md appear at the first work session.
- New session: read handoff.md first to learn where the previous session left off, then build todo.md from tracker.md.
- End of session: write the Closing Report (methodology.md §12 template), then update handoff.md using the §4 schema and tick tracker.md.
- When updating tracker.md as a task completes, also tick the corresponding entry in any todo.md and add evidence links (PR #, CI run, coverage %).

## Cross-doc consistency

- Active tasks in handoff.md must exist in tracker.md with the same ID and acceptance criteria.
- Tracker task `Scope:` and `Design:` links must resolve to real sections in scope.md / design.md. If they don't, fix the link or the referenced doc — don't leave a dangling pointer.
- A change that lands in code without a tracker task is a methodology violation; either backfill the task or surface it to the user before continuing.

## When the user is ambiguous

If the user says "update the docs" without naming which one, ask. The five documents have different cadences and audiences — guessing wrong wastes the session. Likewise, if a requested change would alter the handoff schema, the tracker task format, or any other gate, refuse and point at methodology.md — process changes happen in the SSOT first.

## Anti-patterns

- Inventing new handoff sections or renaming the canonical 8.
- Marking a tracker task ✅ without evidence links (PR, CI, coverage).
- Keeping more than 3 items in todo.md "just in case".
- Editing scope.md or design.md to retroactively justify code that drifted from them — write an ADR or update the spec deliberately, with the user's sign-off.
- Duplicating the gates or checklists from methodology.md into a doc — link instead.
