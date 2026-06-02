---
name: methodology
description: Use whenever applying or enforcing the project's process gates — Definition of Done (DoD), handoff schema, PR checklist, branching rules, coverage thresholds, session workflow, Opening Brief, Closing Report, acceptance criteria, ADRs, or "is this ready to merge". Trigger at every session start (to plan the slice), every session end (to render the Closing Report and update handoff.md), before opening or marking a PR mergeable, and any time the model is tempted to invent a process rule. Use ONLY for process/gate questions; for authoring the project docs themselves use methodology-docs, and for following project-level specs while coding use spec-first-development.
---

# Methodology (SSOT)

The single source of truth for how work is done on this project is `methodology.md`, sitting next to this file. **Read it before applying any gate.** This SKILL.md is an index, not a replacement — if anything here conflicts with `methodology.md`, the SSOT wins.

## When to load and re-read methodology.md

- **Session start** — render the Opening Brief (§12) and confirm the slice fits the workflow (§3).
- **Session end** — render the Closing Report (§12) and update `handoff.md` using the §4 schema.
- **Before declaring "done"** — verify against the Definition of Done (§6).
- **Before opening / approving a PR** — walk the PR checklist (§10).
- **When blocked or ambiguous** — apply §11 (mark ⚠️, pick parallel work, document in handoff).
- **When the model is about to invent a process rule** — stop, re-read the relevant section, link to it instead.

## Section index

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
- Treating this SKILL.md as authoritative; it isn't. The file next to it is.
