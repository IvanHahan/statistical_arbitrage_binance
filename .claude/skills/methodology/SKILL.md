---
name: methodology
description: Use whenever the project is touching its methodology — applying process gates (Definition of Done, handoff schema, PR checklist, branching, coverage thresholds, session workflow, Opening Brief, Closing Report, acceptance criteria, ADRs, "is this ready to merge") OR authoring the methodology documents themselves (scope.md, design.md, tracker.md, todo.md, handoff.md — templates bundled). Trigger at every session start/end, before opening or merging a PR, and on phrases like "write handoff", "update tracker", "add a task", "create scope.md", "document the design", "ADR", "closing report", "definition of done", or "ready to merge". Use ONLY for methodology concerns; for pre-flight git/baseline use dev-guidelines, for git mechanics use git-workflow, and for following project specs while coding use spec-first-development.
---

# Methodology (SSOT + templates)

Two things live in this skill:

1. **The single source of truth for how work is done** — `methodology.md`, sitting next to this file. Read it before applying any gate. If anything here conflicts with `methodology.md`, the SSOT wins.
2. **Templates for the project's methodology documents** — in `templates/`, one per doc type (scope, design, tracker, todo, handoff). Each carries the conventions, headings, and examples that are tedious to reconstruct.

This SKILL.md is the index, not the replacement. Don't paraphrase or duplicate the SSOT — link to specific sections instead.

## When to load and re-read methodology.md

- **Session start** — render the Opening Brief (§12) and confirm the slice fits the workflow (§3).
- **Session end** — render the Closing Report (§12) and update `handoff.md` using the §4 schema.
- **Before declaring "done"** — verify against the Definition of Done (§6).
- **Before opening / approving a PR** — walk the PR checklist (§10).
- **When blocked or ambiguous** — apply §11 (mark ⚠️, pick parallel work, document in handoff).
- **When the model is about to invent a process rule** — stop, re-read the relevant section, link to it instead.

## Section index (methodology.md)

| §   | Topic                       | When you need it                                                  |
| --- | --------------------------- | ----------------------------------------------------------------- |
| 1   | Purpose                     | One-line context for newcomers                                    |
| 2   | Principles                  | When weighing process tradeoffs                                   |
| 3   | Session workflow            | Every session — the read→plan→implement→validate→document→handoff loop |
| 4   | **Handoff schema**          | Every session close. 8 exact headings, no custom sections         |
| 5   | Tasks & acceptance          | Writing or updating tracker tasks                                 |
| 6   | **Definition of Done**      | Before claiming any change is complete                            |
| 7   | Testing & quality           | Coverage thresholds, determinism, benchmark rules                 |
| 8   | Security & secrets          | Secret handling, `.env`, leak response                            |
| 9   | CI expectations             | Pipeline order, failure handling                                  |
| 10  | **Branching & PRs**         | Branch naming, PR checklist (must tick before merge)              |
| 11  | Error recovery & blockers   | Ambiguity, blockers, parallel work                                |
| 12  | Templates                   | Exact Opening Brief and Closing Report shapes                     |
| 13  | Versioning & governance     | Changing the methodology itself                                   |
| 14  | ADRs & Decision Records     | When documenting a binding architectural decision                |

Bold rows are the ones most commonly violated in practice — when in doubt, re-read those first.

## Authoring the project docs

When writing or updating a methodology document, read the matching template before starting. Templates carry the conventions, headings, and examples that are tedious to reconstruct.

| You're writing / updating       | Read                                  | Output path     |
| ------------------------------- | ------------------------------------- | --------------- |
| Project scope, goals, SLOs      | `templates/scope_template.md`         | `docs/scope.md` |
| Architecture, ADRs, conventions | `templates/design_template.md`        | `docs/design.md` |
| Task list, acceptance, status   | `templates/tracker_template.md`       | `docs/tracker.md` |
| Per-session work plan           | `templates/todo_template.md`          | `docs/todo.md` |
| Session close / continuity      | `templates/handoff_template.md`       | `docs/handoff.md` |

### Hard rules per doc

**handoff.md** — Must use the 8 exact headings from methodology.md §4 (Context Snapshot, Active Task(s), Decisions Made, Changes Since Last Session, Validation & Evidence, Risks & Unknowns, Next Steps, Status Summary). No custom sections, no reordering. Status Summary uses one glyph: ⚪ / 🔵 / ✅ / ⚠️ plus a percent.

**tracker.md** — Every task has: ID (`T-###`), owner, status glyph + %, dates, scope link, design link, objective acceptance criteria, evidence, dependencies. Task numbers are sequential and never reused. Acceptance criteria must be testable (no "improve performance" — use "P95 latency <200ms on benchmark X").

**todo.md** — Per-session only. Maximum 3 tasks (1 is best). Subset of tracker.md, not a replacement. Create fresh each session; after the session, progress flows back into tracker.md and a new todo.md is built for next time.

**scope.md** — Living doc. Update the changelog table on every material change. Out-of-scope items are as important as in-scope items — list both.

**design.md** — Living doc. Architectural decisions go in the ADR log (§8 of the template) as numbered `ADR-XXX` entries. For decisions that need more than an inline entry, create a dedicated file at `docs/adrs/adr-NNN-<slug>.md` and reference it from §8. ADRs are immutable once accepted; supersede them with a new ADR rather than editing.

### Cross-doc consistency

- Active tasks in handoff.md must exist in tracker.md with the same ID and acceptance criteria.
- Tracker task `Scope:` and `Design:` links must resolve to real sections in scope.md / design.md. If they don't, fix the link or the referenced doc — don't leave a dangling pointer.
- A change that lands in code without a tracker task is a methodology violation; either backfill the task or surface it to the user before continuing.

### When the user is ambiguous

If the user says "update the docs" without naming which one, ask. The five documents have different cadences and audiences — guessing wrong wastes the session. Likewise, if a requested change would alter the handoff schema, the tracker task format, or any other gate, refuse and point at methodology.md — process changes happen in the SSOT first.

## Binding hard rules (surfaced for fast recall)

These are the rules most easily missed mid-session. They are paraphrased; the SSOT is authoritative.

- **Handoff schema (§4)** — exactly these eight headings, in this order, with no additions or renames: `Context Snapshot`, `Active Task(s)`, `Decisions Made`, `Changes Since Last Session`, `Validation & Evidence`, `Risks & Unknowns`, `Next Steps`, `Status Summary`.
- **Status glyphs (§4, §5)** — only ⚪ (not started), 🔵 (in progress), ✅ (done), ⚠️ (blocked). Status Summary always carries a glyph plus a percent.
- **Acceptance criteria (§5)** — must be objective and testable. "Improve performance" is not acceptance criteria; "P95 latency <200ms on benchmark X" is.
- **Coverage (§7)** — default ≥80% on changed lines unless the project overrides. Tests must be deterministic; record seeds in `handoff.md` if not.
- **DoD (§6)** — a change is Done only when *all* of: design section implemented, lint clean, tests pass, coverage met, security scans clean (or documented exception), `tracker.md` updated with evidence, `handoff.md` updated with §4 schema, PR checklist (§10) satisfied.
- **Secrets (§8)** — never commit. `.env` local only, `.env.example` redacted. On leak: rotate, scrub if needed, log incident in `handoff.md` → Risks.
- **Slice size (§2, §3)** — ≤1 day per slice. If a task can't fit, split it before starting work.
- **Process changes (§13)** — happen in `methodology.md` first, then are referenced elsewhere. Never edit a downstream doc to back-rationalize a process change.
- **ADRs (§14)** — binding decisions get their own file at `docs/adrs/adr-NNN-<slug>.md` when they need more than an inline entry in `design.md` §8. ADRs are immutable once accepted; supersede with a new ADR that references the old one.

## How to cite the SSOT

When applying a rule, reference the section explicitly so the user can audit: "per methodology.md §6, this needs coverage evidence before I can mark T-### done." Don't paraphrase the rule and call it your own.

## Anti-patterns

- Inventing a new handoff section, glyph, or status — the schema is closed.
- Marking a tracker task ✅ without the evidence chain (PR + CI run + coverage %).
- Skipping the Closing Report at session end because "the changes were small".
- Copying gates or checklists from `methodology.md` into another doc — link instead, so the SSOT stays singular.
- Editing `methodology.md` without bumping the version and changelog (§13).
- Editing an accepted ADR instead of writing a new one that supersedes it (§14).
- Editing scope.md or design.md to retroactively justify code that drifted from them — write an ADR or update the spec deliberately, with the user's sign-off.
- Overloading todo.md with more than 3 tasks "just in case".
- Treating this SKILL.md as authoritative; it isn't. The file next to it is.
