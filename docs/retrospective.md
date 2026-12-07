# Simplification review

The worker reads and indexes articles. The API searches them. The review used the local target of 100,000 indexed articles and 20 searches a second with ingestion active. I walked the worker and queue, fetch and URL handling, indexing, the search path and the benchmark checks. The review did not cover dependency internals or a deployment with multiple workers.

## Must fix

1. **Immediate polls depended on two clocks.** A zero-delay poll got a timestamp from the worker. With the worker clock five seconds ahead, Postgres could not claim the job. The immediate poll now has no timestamp. A delayed poll still has one. This saves no lines. The rule is to express "ready now" with the queue's native option.

## Should fix

2. **Trace checks could read partly exported traces.** Tempo can find a trace before its root and all requested stages are visible. The test waits for them under the same deadline and then checks their links and attributes. This adds a few test lines. The rule is to wait for the behavior being tested, with a bound on the wait.
3. **RSS and canonical URLs repeated the HTTP validation.** Both checked the scheme, host, port and whitespace. The small shared function saves a few lines and gives the rules one home. RSS keeps its skip reason. Canonical selection can resolve relative metadata and fall back to the fetched URL. Share common rules at the boundary, and keep each caller's own policy.
4. **Two load runners measured related paths with different defaults.** The cold ramp already checked that new vectors landed during every hold. Put it in the official runner and retire the separate ramp script, which was about 200 lines. The vector comparison still earns its script because it compares exact and indexed search with stage timings. It shares the runtime pool, queries and k6 load driver. The rule is to reuse the existing benchmark before adding another entry point.
5. **Current docs described completed steps as future work.** The runbook even said it had no running services. Trim the diagrams and setup notes to what runs now. Check Mermaid syntax and render it in GitHub before asking for review. The documentation rule puts history in PRs and the decision log.

The first Step 7 run started at host load 9.1. At two minutes the drain rate was 33.5 articles a second and the runner forecast 67 minutes, so it stopped. The benchmark keeps its one-hour bound and now warns about other Compose projects before starting.

With the idle projects paused, the retry passed the rate check and killed the worker halfway through. The restarted worker hit a 10-second job claim timeout in Postgres. Both `main` and this branch passed the same small kill-and-restart check. Each recovered all 16 articles and vectors and produced the same result on rerun. The full retry exposed a failure under load. We kept the immediate poll change and used a copy of the saved 100,000-article index for the other checks. [Full retry](benchmarks/007-retry-stopped.json) · [Small restart checks](benchmarks/007-small-restart.json)

The follow-up passed freshness and the 20 searches/s hold. It started the cold ramp with 100,099 vectors, saw its first 503s at 40/s and found 17 of 20 known articles. It ran the same two phases that `news bench` runs after replay. [Follow-up data](benchmarks/007-steady-verification.json)
