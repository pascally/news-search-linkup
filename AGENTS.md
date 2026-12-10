# News search engine — working context

Take-home for Linkup, backend focus. Users search news articles and get a ranked list.
Text only; multimodal is future work, documented in the README.
Focus: a reliable backend first (ingestion, freshness, reliability, observability), then speed. Search relevance is not a target: ranking sits behind the `index/` contract and the `rank/` stage, so it can improve later without touching ingestion. No over-engineering.

These rules take precedence over any skill. When a skill contradicts them, follow this file and tell me about the conflict.

## Targets

Five numbers a user would notice. They are estimates until the final end-to-end measurement fills the Status column. If a measurement misses a target, log it in `docs/decisions.tsv` and ask me before changing the target.

| What | Target | How it is checked | Status |
|---|---|---|---|
| Response time | p95 under 200 ms, p50 around 100 ms | Server side, with 100k articles indexed | Passed with indexing active. At 20/s the cold ramps measured 18–19 ms p50 and 35.5–42.8 ms p95. |
| Search load | The response-time target holds at 20 searches a second with ingestion running; report the rate where it breaks | Load test ramping up the rate; overload returns errors quickly instead of piling up | Both cold ramps had zero 503s at 20/s. The first 503s came at 80/s in the original ramp and 40/s in the repeat. |
| Freshness | 95% of articles searchable within 10 min of appearing in their feed | Feeds polled every 5 min | Passed. Both runs made all 70 timed articles searchable within ten minutes. The slowest took 5 min 4 s. |
| Ingestion | 100k articles a day | Replay of a saved corpus: live feeds supply far fewer | Passed on replay. 100,000 became searchable in 29 min 34 s, at 56.4/s. |
| Reliability | A crash loses nothing and duplicates nothing | At scale: kill the worker halfway through a replay of the saved corpus, restart, compare with the expected list, and report the time to drain | The completed replay recovered 100,000 articles without duplicates in 12 min 43 s after the kill. The latest full retry stopped on a Postgres job claim timeout after restart. A 16-article restart check passed on `main` and the cleanup branch. |

### Resource budgets

Docker gets 8 GB (about 7.75 usable). A budget is a starting point: a measurement above it gets a decision row and my approval. Each cap is an environment variable.

| Service | Memory | Processor |
|---|---|---|
| Postgres | 1.5 GB | Shared |
| Search API | 512 MB | Shared |
| Ingestion worker | 512 MB | At most half the cores, so replays cannot starve search |
| Local Grafana | 1 GB | Shared |
| Reserve | About 4 GB | For a component that removes more complexity than it adds |

Measure process memory (`anon` in the container's `memory.stat`), not `docker stats`, which counts reclaimable file cache.

## Design rules

- No remote call on the query path: the query embedding runs locally.
- Streaming ingestion through a queue, never a daily batch.
- **Scaling seams, built from day one.** Storing an article and indexing it are separate steps joined by their own queue, so indexing can get more workers, be rebuilt, or run beside a second engine during a migration. The embedder contract takes a batch of texts, so batched or GPU serving plugs in later without a contract change. Search reads through its own database URL, which defaults to the main one, so it can move to a read replica by configuration. Nothing else is built for scale: the scaling path lives in `docs/components.md`.
- Every ingestion step is idempotent: upsert on canonical URL; the content hash decides whether the stored article changed. A rerun, or a restart after a crash, converges to the same state.
- Retries with backoff; failures go to a dead-letter store, never dropped silently. A slow or broken feed never blocks the others.
- Stateless API, config through env vars, same images locally and deployed. `docker compose up` needs no account or key.
- From a fresh clone, `make setup` then `make check` work with no manual step; versions are pinned. `news doctor` says what is missing and how to fix it.
- **Observability, sized to the targets.** Each target has a metric: search duration, feed-to-searchable delay (from the first-seen time that discovery records), articles ingested by outcome (indexed, duplicate, failed), and retries and dead letters. Traces have one span per stage, so a slow search shows which stage; each queued message carries `traceparent`, and its consumer starts a new trace linked to it. Logs are JSON with the trace ID: one line per polling cycle, and a warning or error with the source whenever something fails or reaches the dead-letter store. Add nothing else until a question needs it.
- **Relevance is checked, not targeted.** `eval/queries.csv` holds about 20 known-item queries, each a paraphrase of one stored article (not its headline), with that article's URL. The check passes when the article is in the top 10, and fails below the recorded baseline. No graded judgments.
- Tests never touch the network: `tests/conftest.py` blocks outside connections. Use recorded feeds and pages.

## Code structure

One folder per search stage, so that swapping a component stays inside its folder. The boundaries are fixed; what happens inside a folder is yours. Components and their scaling path: `docs/components.md`.

```text
src/news_search/
  model.py        shared types: FeedItem, Article, Query, Hit (no I/O)
  collect/        contract.py · rss.py · http_fetcher.py
  process/        extract.py · canonical_url.py · dedup.py
  embed/          contract.py · local.py        (used by both paths)
  index/          contract.py · postgres.py
  query/          parse.py
  rank/           fusion.py                     (a reranker plugs in here later)
  storage/        articles.py · queue.py        (Postgres, source of truth)
  pipelines/      ingest.py · search.py         (stage order and spans)
  api/  cli/      entry points
  config.py  telemetry.py
  wiring/         ingest.py · search.py         (the only code that picks implementations)
tests/contract/   one suite per contract, run on every implementation
tests/unit/  tests/integration/
eval/             queries.csv · baseline.json
```

A folder appears with its first real code: no empty stubs.

- **Two paths, two processes, one image.** Ingestion and search meet only in `storage/` and `index/`.
- **Imports point one way:** entry points → `wiring` → `pipelines` → stages → `model`. Stages never import each other, and only `wiring/` and tests import an implementation. The PR that adds a folder adds its rule to `tests/unit/test_import_boundaries.py`.
- **Contracts only where a second implementation is expected:** feed parser, fetcher, embedder, index. Everything else is plain functions or concrete Postgres modules.
- **The index returns ranked lists, not scores**, and `rank/` fuses them by position. The index can be rebuilt from `storage/` without refetching.
- **Vectors record their model and dimension**; startup refuses a mismatch.

## Python code

- Python 3.14. `mypy --strict`; ruff, including formatting.
- Contracts are `typing.Protocol`; shared types are frozen dataclasses; Pydantic stays at the edges (API, config, external payloads).
- Parse external data once, where it enters, then trust the types.
- Intent is visible in the code: one parameter, one meaning (no `None` versus `{}` used as a hidden mode); names say what a value is for; a branch that matters is explicit, not implied by truthiness.
- Business logic is pure functions; clients, clocks and settings are passed in, never global.
- No `Any` outside an edge, no bare `except`, no default that hides a failure. Every outbound call has a timeout.
- CPU work (extraction, embedding) leaves the event loop through `asyncio.to_thread` with a concurrency limit; a plain executor loses the trace.
- Use `logging`, never `print`. Telemetry is set up once in `telemetry.py`; OpenTelemetry calls stay there and in `pipelines/`.
- Comments say why, not what.

## Non-goals

- No link-following crawler or GDELT: RSS handles discovery; news sitemaps are the first extension (see `docs/components.md`).
- No sharding, multi-node cluster or Kubernetes.
- No component added "for scale later": scaling is written in `docs/components.md`.
- No relevance tuning: ranking quality is future work for data scientists. A reranker or another index plugs in behind `rank/` or the `index/` contract.
- No auth; at most a minimal UI.

## How we work

I decide, review and merge. You build, verify and report. Write everything in English, even when I write in French.

1. **Spec.** For a feature, draft `docs/specs/<number>-<name>.md` from `docs/specs/000-template.md`, in a few lines, then stop. Write no code until I accept it in chat; then set `Status: accepted` yourself. Small fixes skip this step.
2. **Build.** Write the checks first, then the code. Run `make check`. If the change touches code, give the diff and the spec to one fresh subagent running the `ponytail-review` skill before opening the PR; it also checks that the PR's diagrams match the code. Fix every must-fix finding, starting with a test that reproduces it; fix other findings when cheap. Then open the PR from the template. For a code PR, run `teach` once on its diff, as if no one is there to ask follow-up questions, and post the explanation as a PR comment titled "Walkthrough".
3. **Merge.** I review and merge. I ask for changes in review comments on the PR, not in chat: answer each comment in its thread with what you changed. Merging also approves the decision rows in the PR.

One open PR at a time, branched from an up-to-date `main`. Between spec and PR, work without asking. Ask me first, with 2–3 options and your pick, before: a design choice the spec does not settle, a new dependency or service, a change to a contract, the API, the data schema or a target, work outside the spec, or a third attempt at the same problem.

- **Prompts:** mine are short: the step and what I want. The detail lives in the repository: each step in `docs/roadmap.md`, the rules here, and change requests in PR review comments. Read those before asking me.
- **Order:** follow `docs/roadmap.md` unless I say otherwise.
- **Diagrams:** a PR shows its change in one or two Mermaid diagrams, chosen by what changed (class diagram for types and contracts, ER diagram for tables, sequence diagram for a flow across components or outside systems, flowchart for stage order), with new elements highlighted. A PR that changes types, tables or one of the flows also updates the matching diagram in `docs/architecture.md`.
- **Choices:** compare one or two options in `docs/components.md` (pros, cons, when to switch) and pick.
- **Components before generated code:** prefer an established free component over writing the code, whenever it meets the targets, the resource budgets and the reliability bar, even if it is slightly slower. Reliability comes first, then less code to own, then speed. Before writing infrastructure (queues, retries, scheduling, migrations, model loading, settings, test plumbing, load testing), propose the component with the hand-written alternative and its estimated size; I approve the dependency. For a few lines, no dependency.
- **Benchmarks:** run one whenever a question needs a number, with a committed script so anyone can rerun it. A full run takes at most one hour of wall time, setup included, and three runs per side are enough: this overrides the five runs in `benchmark-checklist`. State the time estimate before starting; a longer run needs my approval. Record it in `docs/benchmarks.md` (method, runs, spread, limiter), and add a decision row if it changes a choice.
- **Checks:** never weaken one to get to green: no deleted or skipped test, looser threshold or new lint exception without my approval.
- **Decisions:** one row per decision in `docs/decisions.tsv`, written with `bash .agents/skills/show-me-your-work/scripts/log.sh docs/decisions.tsv <phase> <decision> <why> <evidence> <result>`. `why` names the rejected options; `evidence` is a repository file, `PR <number>` or an https link. Never edit a past row: a reversed decision gets a new one.
- **Context:** if a task needed something that existed only in our chat, write it in the repository: rules here, steps in `docs/roadmap.md`, design in `docs/architecture.md` and `docs/components.md`, settings and runbooks in `docs/operations.md`, measurements in `docs/benchmarks.md`.
- **Skills** are in `.agents/skills`; Claude Code reads the same files through the `.claude/skills` link. Call one by name (`$name` in Codex, `/name` in Claude Code), or read its `SKILL.md` when it is not loaded. Use `ponytail-review` before code PRs, `ponytail-audit` for the simplification pass at roadmap step 7, `show-me-your-work` for decisions, `principle-test-behavior-not-implementation` for tests, `benchmark-checklist` for performance numbers, `teach` for the Walkthrough comment and when I ask to understand a PR or a part of the system (it calls `how`, `why` and `unslop`). Others only when I ask.
- **Reports:** start with the outcome in one sentence (done, blocked, or a question). Then at most five bullets: what changed, how it was verified, what needs me. Details go in the PR. Plain words, at most one question.
- **Writing:** specs, PR descriptions and docs are read by someone new to the project. Use short, plain sentences that say what happens ("saved copies of real feed responses, parsed offline"), not packed phrases ("recorded bytes"). Run `unslop` on them before you stop.
- **Documentation:** docs describe the current system. History lives in PRs and `docs/decisions.tsv`.

## GitHub

- The repo belongs to `pascally`; the machine's default `gh` account may differ. Run `gh` as `GH_TOKEN="$(gh auth token --user pascally)" gh …`. Never run `gh auth switch` or print a token.
- Git identity and push credentials are set in this repo's local config. Do not change them.
- Every change goes through a branch and a PR; never push to `main`.
- If a sandbox blocks network or keychain access, request approval to run `gh`, git writes, downloads and Docker outside it. A network or token error inside a sandbox is not a failed check.

## Definition of done

A check that does not exist yet is added by the PR that introduces what it checks. A task is done when everything that applies is true:

1. `make check` passes locally and CI is green on the PR.
2. The spec's checks pass. New behaviour has a test of what a caller observes, using recorded fixtures. A new implementation passes its contract suite.
3. Ingestion changes pass the replay test: rerun, or kill mid-batch and restart, gives the same count and no duplicates. Ranking and performance changes show `news eval` or `news bench` results.
4. Decisions have a row, and the docs and their diagrams are updated when what they describe changed. The README stays a one-screen entry point, under 400 words: new settings and operations go in `docs/operations.md`, not the README.
5. The PR description follows the template: everything above Agent notes fits on one screen, so I can decide from it where to look.
