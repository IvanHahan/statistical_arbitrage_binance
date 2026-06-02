---
name: git-workflow
description: Use for git mechanics on this project — branch creation and naming, worktrees, fanning out parallel subagents on independent tasks or ADRs, Conventional Commits, rebase vs merge, pre-commit hooks, stash vs WIP commit, force-push safety, branch cleanup, and tagging. **Always confirm with the user before committing, pushing, merging, deleting a branch, force-pushing, or tagging a release.** Trigger phrases include "create a branch", "new feature", "bugfix", "fix branch", "worktree", "parallel work", "fan out", "subagent", "conventional commit", "rebase", "squash", "pre-commit", "stash", "WIP", "tag a release", "clean up branches", "commit", "push", "merge". Use ONLY for git mechanics; for pre-flight checks (classify work, test baseline, pick branch) use dev-guidelines, and for process gates (DoD, handoff, PR checklist) use methodology.
---

# Git workflow

The mechanics layer. Pre-flight (classify → branch decision → green baseline) lives in `dev-guidelines`; process gates (DoD, handoff, PR checklist) live in `methodology`. This skill assumes those have been done.

## Guardrails — actions that require explicit user consent

These are state-changing actions with shared or irreversible consequences. Do **not** perform any of them silently. Before running the command, name it in the chat with a one-line consequence and wait for the user to say go.

- **Commit** — confirm the staged files, the message, and whether to amend or squash existing commits. Don't sweep untracked files the user hasn't reviewed.
- **Push** — confirm the target remote and branch. For the first push of a branch, propose `git push -u origin <branch>`. For subsequent pushes, confirm whether `--force-with-lease` is intended.
- **Merge** — confirm source branch, target branch, and merge strategy (merge commit, squash, remerge, fast-forward). PR merges usually go through the platform (GitHub UI / `gh pr merge`), not raw `git merge` — confirm which path the user wants.

Related actions that also warrant confirmation before executing: deleting a branch (`git branch -D`, `git push --delete`), force-pushing, rewriting published history, tagging a release, and `git reset --hard` / `git clean` on shared state.

When in doubt, draft the exact command, paste it in the chat with a one-line explanation of what it does and what it would change, and wait for explicit "go" before running. Drafting and running are not the same action — drafting is encouraged, running requires consent.

## Branch prefixes

| Prefix         | Use when                                                                  |
| -------------- | ------------------------------------------------------------------------- |
| `feature/<slug>` | New functionality, new strategy, new module                              |
| `fix/<slug>`     | Bug fix (project convention — not `bugfix/`)                             |
| `chore/<slug>`   | Tooling, dependency bumps, non-functional cleanup                         |
| `refactor/<slug>` | Restructuring with no behavior change                                    |
| `docs/<slug>`    | Documentation-only changes                                                |
| `test/<slug>`    | Test-only changes (new test suite, missing regression tests)              |
| `hotfix/<slug>`  | Urgent production fix that must skip the normal release line              |
| `release/<slug>` | Release prep (version bumps, changelog aggregation)                       |

`<slug>` is kebab-case, 2–5 words, descriptive of the outcome (e.g., `feature/pair-discovery-engine`, not `feature/changes`).

## Worktrees

Use a worktree per branch whenever you need a branch live without disrupting the current checkout (multi-task sessions, parallel subagents, reviewing a teammate's branch locally).

```bash
# Create
git worktree add .worktrees/<branch-slug> -b <branch-with-prefix> origin/main

# List
git worktree list

# Remove (after the branch is merged or abandoned)
git worktree remove .worktrees/<branch-slug>
git branch -d <branch-with-prefix>                # local
git push origin --delete <branch-with-prefix>     # remote, if pushed
```

Convention: worktrees live under `.worktrees/<slug>/` (relative to repo root) and are gitignored. Prune stale worktree metadata with `git worktree prune` after manual deletes.

## Fan-out: parallel work on independent tasks

Parallelize when work is **mechanically independent** — disjoint file scope, no shared schema change, no cross-imports between slices, and the ADRs/tasks don't depend on each other in `docs/TRACKER.md`. Don't parallelize tasks that share a module, a public API, or a database migration.

The pattern:

1. From the main checkout, create one worktree per parallel task: `git worktree add .worktrees/<slug> -b feature/<slug> origin/main`.
2. In each worktree, fan out a subagent (or work in series) with a clear contract: task ID, acceptance criteria, file scope, what to leave alone.
3. Each subagent works, commits, and pushes its own branch. They don't share filesystem state.
4. Merge back serially in dependency order (least-dependent first) to surface conflicts early.
5. After all merges: delete worktrees (`git worktree remove`), prune, and verify CI on the integrated branch.

Subagent contract must include: the task's tracker ID, the exact files in scope, the acceptance criteria, and an explicit "do not touch X" list. Without those, parallel work merges will fight.

## Commits (Conventional Commits)

This project's recent history is inconsistent (`updated methodology skills`, `fix consumer error`); adopt Conventional Commits going forward and rewrite older history only if asked.

```text
<type>(<scope>): <subject>

<body — wrap at 72 cols; explain what and why, not how>

<footer — e.g., Closes: T-###, Refs: docs/adrs/adr-NNN-*.md>
```

Types: `feat`, `fix`, `docs`, `style`, `refactor`, `test`, `chore`, `perf`, `build`, `ci`. Subject is imperative mood, ≤72 chars, no trailing period. Scope is the module/area (`feat(strategies): add multivariate cointegration basket`). Reference the tracker task in the footer (`Closes: T-042`) and any relevant ADR (`Refs: docs/adrs/adr-001-...`).

## Stash vs WIP commit

- **Stash** for short, transient interruptions (need to switch branches for a quick look, then come back). WIP commit for anything longer than an hour.
- **WIP commit** for in-progress work that needs to be parked. Use the format `wip(<scope>): <note>` so it's greppable. The commit should still pass `pre-commit` and `make lint` (avoid parking red work).
- Never stash uncommitted secrets, env edits, or partial migrations.

## Rebase vs merge

- **Rebase** a feature branch onto `main` before opening or refreshing a PR: `git fetch origin && git rebase origin/main`. Linear history, easier review.
- **Merge** when integrating an approved PR (use the platform's merge button; don't `git merge` from the CLI for PRs).
- **Never rebase a branch that someone else is also working on** — diverging histories create silent conflicts.

## Pre-commit hooks

The repo has `.pre-commit-config.yaml` (black, isort, flake8, hygiene hooks) but it's not installed by default. After cloning:

```bash
make install-dev   # or: pip install pre-commit && pre-commit install
```

Hooks run on every commit. If a hook fails, fix the cause — don't bypass. The only acceptable use of `--no-verify` is to commit a work-in-progress that will be amended/squashed before push; never on a commit that will land in `main`.

## Force-push safety

- `git push --force-with-lease` only on **your own** feature branch, after a rebase or amend.
- Never force-push `main`, `master`, `development`, or any branch others may have based work on.
- `--force-with-lease` (not `--force`) — it checks the remote hasn't moved since your last fetch.

## Branch cleanup

After a PR merges:

```bash
git fetch origin --prune
git worktree remove .worktrees/<slug>           # if a worktree was used
git branch -d <branch>                          # local, safe-delete (refuses if unmerged)
```

`git fetch --prune` removes remote-tracking refs for branches deleted upstream. Run it periodically to keep `git branch -r` honest.

## Tags & releases

Annotated tags only (`git tag -a v0.2.0 -m "..."`), pushed explicitly (`git push origin v0.2.0`). Tag names follow semver (`vMAJOR.MINOR.PATCH`). Pre-1.0 projects may use `v0.MINOR.PATCH` and signal breaking changes in the body. Don't tag from a dirty tree.

## Anti-patterns

- Long-lived feature branches (open >2 weeks, dozens of commits) — rebase and re-scope or close.
- Mixing refactor + feature in the same commit. Refactor first as its own PR, then add the feature.
- Committing secrets, `.env` contents, or API keys. Rotate immediately if it happens (§8 of methodology.md).
- Pushing directly to `main` or a shared branch.
- "WIP" branches that linger after the work landed elsewhere — delete them.
- Running tests only locally before push; CI exists for a reason (methodology.md §9).
- Force-pushing a branch others have based work on.
