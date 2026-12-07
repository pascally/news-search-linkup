# Roadmap

One section per step. My prompt names the step; this file holds the detail, and the step's spec starts from its section. When a step teaches something a later step needs, update that later section in the same PR.

## 1. RSS discovery

- **Goal:** turn a handful of real news feeds into feed items, each with the time discovery first saw it.
- **Done when:** saved RSS and Atom responses produce usable `FeedItem`s offline, with one warning per feed when needed and failures isolated.
- **Notes:** choose feeds with steady volume, RSS or Atom, and record them as fixtures.

## 2. Fetch and extract

- **Goal:** download each new article page with a limit per site, and extract its text.
- **Done when:** recorded pages give clean text, a canonical URL and a content hash; a slow or failing site does not hold up the others.
- **Notes:** `httpx` with timeouts, `trafilatura` ([components](components.md)). Respect `robots.txt`.
  Two PRs: polite fetching first, then extraction with Trafilatura metadata, canonical URL and hash.

## 3. Storage, queue and worker; Compose, telemetry, local Grafana

- **Goal:** ingestion runs as a long-lived worker that polls feeds every 5 minutes, queues work in Postgres and stores articles idempotently.
- **Done when:** `docker compose up` starts Postgres, the worker and Grafana with no account. Killing the worker mid-batch and restarting loses nothing and duplicates nothing. Failures retry with backoff, then reach the dead-letter store. The metrics, traces and logs of the observability rule show in Grafana.
- **Notes:**
  - Approved components: Procrastinate and Psycopg for jobs and storage, and Alembic for migrations. Scope and size estimates are in spec 003.
  - Keep one current article per canonical URL. Use its content hash for change detection. Reuse Procrastinate's retained failed jobs and native CLI for dead letters.
  - Poll conditionally (`ETag`, `Last-Modified`), so an unchanged feed costs one cheap request.
  - With one worker, per-site backoff can stay in memory: no table until several workers share it.
  - Three PRs: storage and pipeline first, then retries, dead letters and crash recovery, then Compose and telemetry. The original first PR is estimated above about 1,000 lines outside tests.

## 4. Embeddings and index

- **Goal:** articles become searchable by their words and by their meaning.
- **Done when:** Postgres keeps word search current with a generated `tsvector` and GIN index. Plain Procrastinate tasks commit hash-checked vectors before acknowledgement, survive crashes and rebuild from storage without refetching. Startup rejects a model or dimension mismatch.
- **Notes:** [Accepted spec 004](specs/004-embeddings-index.md) uses approved FastEmbed and pgvector in one PR. Benchmark single-article embedding under the existing CPU cap; propose batching only if it cannot reach 30 articles a second. The embedder contract still accepts a batch, with one article passed per task.

## 5. Search API

- **Goal:** `GET /search?q=` and `news search` return ranked articles.
- **Done when:** API and CLI return the same ranked articles, with a span per stage, and the API returns 503 immediately when its search counter is full.
- **Notes:** [Accepted spec 005](specs/005-search-api.md) proposes one PR. Reuse step 4's embedder and index reads, then merge by reciprocal rank fusion. FastAPI serves one process with one counter. Add the API to Compose under 512 MiB; load testing stays in step 6.

## 6. Final measurement of the targets

- **Goal:** fill the Status column of the Targets table in `AGENTS.md` with measured numbers.
- **Done when:** `news bench` reports latency at 100k indexed articles, the search rate where it breaks, ingestion speed, freshness and crash recovery. The known-item check passes and the results are in `docs/benchmarks.md`.
- **Notes:**
  - [Accepted spec 006](specs/006-final-measurement.md) keeps two PRs. Freeze the corpus first, then measure with k6. Start each PR from an up-to-date `main`.
  - Replay on half the Docker cores. Check the rate after two minutes and stop if the run cannot fit in one hour, including setup and cleanup.
  - After the replay, measure freshness with five-minute feed polls. The cold search ramp uses cap four and a paced feed that releases about 1.2 articles a second. Report p95, 503s and newly searchable articles at each rate.

## 7. What was left out, scaling path, simplification pass

- **Goal:** explain what was left out and why, and show when the measured system would need to scale.
- **Done when:**
  - The README names the deferred items and gives the reason for each. `docs/components.md` gives measured triggers for scaling, sampling and changing overload handling.
  - `docs/retrospective.md` records the audit, the size of each fix and the rule that could have prevented it.
  - `docs/process.md` links to the PR review comments and decision rows where I changed the plan or scope.
- **Notes:**
  - [Accepted spec 007](specs/007-simplification.md) lists the decisions. The [decision log](decisions.tsv) has the approved choices and their evidence.
  - `news bench` runs the cold search ramp. `scripts.bench_search_modes` compares HNSW settings against exact search.
