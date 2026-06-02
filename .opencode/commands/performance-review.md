Run a performance-focused code review via the `performance-reviewer` subagent.

Usage: /performance-review $ARGUMENTS

If $ARGUMENTS is empty, review uncommitted changes (`git diff` + `git diff --staged`).
If $ARGUMENTS is a file path, review that specific file.
If $ARGUMENTS is a directory, review all files under it.
If $ARGUMENTS is a branch name (e.g. `main`, `development`), review changes vs that branch.

Delegate to the `performance-reviewer` subagent with the resolved scope. Do not edit code, run benchmarks, or execute commands yourself — the subagent is read-only.

Focus the review on:
1. **Algorithmic complexity** — quadratic/worse loops, repeated scans, redundant copies, hot-path regex compilation, unbounded recursion/memoization.
2. **I/O & data access** — N+1 queries, sequential awaits that should be concurrent, sync I/O inside async, over-fetching, missing pagination.
3. **Memory & allocation** — unbounded caches, large object retention, string concat in loops, `iterrows()`-style Python loops over arrays.
4. **Concurrency** — GIL-bound CPU, coarse locks across I/O, missing `Semaphore`/bound on task fan-out, per-request client instantiation.
5. **Caching opportunities** — pure functions called repeatedly, model/tokenizer init on hot paths, per-request `httpx.AsyncClient` instead of reused.
6. **Data structures** — `list` used for membership checks, linear scans where an index would help.
7. **Network & serialization** — oversized payloads, repeated TLS handshakes, polling vs streaming.
8. **Logging cost** — eager f-strings / heavy `repr` on hot paths, debug logs left enabled in prod.

Quantify findings ("called N times per request", `O(n²)`, "~Xms per call expected") and distinguish hot path from cold path.

Respect existing conventions in `AGENTS.md` and `docs/DESIGN.md` — e.g. do not recommend sync/async mixing even if it "looks faster."

Report findings as: 🔥 Critical, ⚠️ High-impact, 💡 Nice-to-have, 📊 Measurement recommendations.
