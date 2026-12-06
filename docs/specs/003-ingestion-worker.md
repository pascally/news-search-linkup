# 003 Storage, queue and worker

Status: accepted

## Goal

Deliver roadmap step 3 in three PRs. Build storage and the ingestion pipeline first, then failure handling and crash recovery, then Compose and telemetry. The completed step runs without an account or key.

### Approved components

Use the approved Procrastinate and Psycopg for jobs and database access, and Alembic for migrations. Keep Postgres as the only data and queue service. The [comparison](../components.md#components-for-step-3) records the alternatives. Pin compatible releases and images during the build.

### Size estimates and split

The original storage, worker and reliability PR is estimated at 1,050–1,600 lines outside tests. Split it because it exceeds about 1,000 lines.

| PR | Scope | Estimated lines outside tests |
|---|---|---:|
| 1 | Storage and migrations: 300–450. Polling, pipeline, worker wiring, settings and docs: 400–550. | 700–1,000 |
| 2 | Retry policy and failed-job integration: 150–250. Recovery, replay script, settings and docs: 200–350. | 350–600 |
| 3 | Compose, health checks and resource limits: 200–300. Telemetry, Grafana provisioning, verification scripts and docs: 450–700. | 650–1,000 |

These are rough planning estimates, not measured counts. They include hand-written Python, SQL, migration setup, configuration, scripts and documentation. They exclude tests, saved test fixtures, generated lockfiles and dependency code. The comparison's queue-adapter estimate covers only part of PRs 1 and 2. Recheck the breakdown before building each PR.

### PR 1: Storage and pipeline

- Add the CLI command `news migrate`. It creates the `feeds`, `discoveries` and `articles` tables, plus Procrastinate's tables for jobs, events, workers and scheduled tasks. Running it again changes nothing. Concurrent commands apply each migration once. Workers refuse a missing or incompatible schema and explain how to fix it.
- Add the CLI command `news worker`. It polls configured feeds every five minutes through jobs stored in Postgres. Save and resend each feed's `ETag` and `Last-Modified` headers so the server can answer 304 when the feed has not changed. A 304 creates no discoveries. A failed feed leaves other feeds able to progress. Feed downloads use deadlines, body size limits and site pacing.
- Call `RssSource.parse` on each downloaded feed body to produce feed items. Save each discovered URL and its original UTC `first_seen_at`. Commit discoveries, their fetch jobs and the feed's headers together. Repeated polls keep the earliest discovery time and create no second fetch job for the same URL. A crash before commit leaves these writes safe to repeat.
- Each fetch job calls `HttpFetcher.fetch` to download the page, then the bounded extraction callable runs `extract` to produce its text, title, canonical URL and hash. `Store.save` stores the result. Run one worker process with one shared fetcher and one bounded extraction callable. Storage and Procrastinate share one Psycopg connection pool. Site cooldowns stay in memory.
- Keep one current article per canonical URL, with no history. Compare the incoming content hash with the stored hash. An equal hash is a duplicate and creates no indexing job. A different hash updates the existing article. Preserve the earliest discovery time.
- Commit each new or changed article and its indexing job together. The job contains the article ID and expected content hash. Step 4 must check that hash before writing to the index. Mark the discovery complete in the same transaction. Procrastinate marks the fetch job successful only after this commit. Repeating a completed discovery creates no second article or indexing job.
- Include `traceparent` in fetch and indexing jobs now. Leave indexing jobs waiting until step 4 adds their consumer. Store the current article text so the index can be rebuilt without downloading the pages again.

PR 1 proves atomic writes and repeatable ingestion. Retry policy, terminal-failure operations and automatic recovery after a hard kill are completed in PR 2.

### PR 2: Retries, failed jobs and crash recovery

- Configure Procrastinate retries with exponential backoff and jitter. Respect the fetcher's capped `Retry-After` pause. Scheduling retries must leave healthy feeds able to progress.
- Use Procrastinate jobs with status `failed` as the dead-letter store. Keep their source, payload, attempt count, original discovery time and trace context. Configure retention to preserve failed jobs. Reuse its native administration CLI to inspect and retry them. Retrying preserves the original discovery time and job history.
- Add project code only for a documented missing capability, such as durable error details that the library only exposes through logs. Use its APIs for job operations. Do not add a separate dead-letter queue, table or project CLI that duplicates existing features. Document the actual native commands and their experimental shell status in `docs/operations.md`.
- Recover jobs left running by a killed worker using Procrastinate's heartbeat and stalled-job APIs. Enable a recovery task; heartbeats alone do not requeue those jobs. A normal shutdown stops claiming jobs and drains running work. A forced stop leaves committed work recoverable.
- Add a replay and crash check against local Postgres, using saved feed and page responses. Run ingestion again, then kill the worker during another run and restart it. Include a crash after the article and indexing job commit but before Procrastinate marks the fetch job successful. Repeating that job must leave the expected current article and indexing job count unchanged.

New environment settings cover database URLs, feed URLs, polling, worker concurrency, database timeouts, retry limits and stalled-job recovery. Keep the existing fetch and extraction settings. Proposed defaults are eight active jobs, five attempts including the first, a five-second retry base, a 300-second retry cap and a 60-second stalled-worker threshold. These limits are provisional and configurable; the polling default remains five minutes. Invalid settings fail explicitly. Document names and defaults in `docs/operations.md` and `.env.example`.

### PR 3: Compose and telemetry

- `docker compose up` runs migrations, Postgres, the ingestion worker and local Grafana with persistent volumes and health checks. Use one application image that also supports the future search process. `news doctor` checks configuration, database connectivity and schema readiness, and gives remedies.
- Use the OpenTelemetry SDK and exporters with the planned `grafana/otel-lgtm` development image. Emit ingestion outcomes, retry and dead-letter metrics; one span per ingestion stage; JSON logs with trace IDs and source URLs; and one summary per polling cycle. Consumers start a new trace linked to each job's `traceparent`. Indexed outcomes, feed-to-searchable delay and search duration begin when those stages exist. Do not report stored articles as indexed now.
- Provision Grafana views and document queries that find a failed source, retry, dead letter and slow stage. Export failures must not stop ingestion. Recheck crash recovery with telemetry enabled.
- Apply the existing environment-configurable memory and CPU budgets. Check process memory through `memory.stat`'s `anon`, including during saved-input replay. A budget miss gets a decision row and user approval before changing the cap. This step does not claim the final scale targets are met.

## Out of scope

Embeddings, an indexing consumer, search, ranking and API work start in later steps. No article history, broker, multi-worker coordination, article recrawl schedule or new crawler is added. Final 100k-article scale and performance measurements remain in step 6.

## Checks

All publisher responses come from saved feeds and pages. Tests may contact local Postgres and telemetry services, never public sites. PRs 1 and 2 use local Postgres before the full Compose stack arrives in PR 3. Add every command below with its implementation.

| Command | Expected result |
|---|---|
| `uv run --offline --no-sync pytest -q tests/unit/test_config.py tests/unit/test_worker.py` | PR 1 covers settings, conditional polling, original discovery time and duplicate scheduling. PR 2 adds backoff, terminal failures and retry scheduling. Healthy feeds keep progressing. |
| `make check-integration` | PR 1 proves migration reruns and atomic discovery/job and article/job writes. Equal hashes add no job; changed content updates one article row and adds the expected job. Concurrent or repeated delivery creates no duplicates. PR 2 verifies native failed-job inspection and retry, retained context and any missing error-detail integration. |
| `uv run --offline --no-sync python scripts/replay_ingestion.py --verify-restart` | PR 2 runs saved feeds and pages against local Postgres. It repeats ingestion, kills the worker and restarts it. Include a crash after the article and indexing job commit but before the fetch job is marked successful. The final article hashes and indexing jobs match the expected result without duplicates. Report recovery and drain time. |
| `docker compose up -d --wait`, then `docker compose exec worker news doctor` | PR 3 starts the documented stack without credentials or manual migrations. Restarts preserve stored articles and pending jobs. Resource caps are present. |
| `uv run --offline --no-sync pytest -q tests/integration/test_telemetry.py` | PR 3 exposes the expected metrics, linked traces and JSON logs in the local backend. A failing source can be followed through retries to its retained failed job. An unavailable exporter does not stop ingestion. |
| `make setup`, then `make check` | Every PR passes formatting, lint, strict types, offline tests and decision validation. Import rules cover the new storage and pipeline folders. |

Each PR updates its diagrams and operations guide. PR 1 adds the storage ER diagram and queue flow. PR 2 adds failure and recovery behavior. PR 3 adds deployment and telemetry flow diagrams. The README remains under 400 words.
