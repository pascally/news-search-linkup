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

- Add migrations and `news migrate`. Applying migrations again changes nothing. Concurrent migration commands cannot apply the same change twice. Workers refuse a missing or incompatible schema with a remedy.
- Add `news worker`. Poll configured feeds every five minutes through durable scheduled jobs. Save `ETag` and `Last-Modified`; send them on later polls. A 304 discovers nothing. A broken feed does not stop other feeds. Feed downloads also have deadlines, size limits and site pacing.
- Persist each discovered URL and its original UTC `first_seen_at`. Record discoveries, enqueue their fetch jobs and advance the feed's conditional-request state in one transaction. Repeated polls keep the earliest discovery time and do not enqueue the same discovered URL again. A crash before commit leaves the poll safe to repeat.
- Fetch and extract queued articles using the existing stages. Reuse one fetcher and one bounded extraction callable for the worker lifetime. Keep one worker process for this step; site cooldowns stay in memory. Polling must leave healthy feeds able to progress.
- Keep one current article per canonical URL, with no article history. Compare the incoming content hash with the stored hash. An equal hash is a duplicate and creates no indexing job. A changed hash updates the existing article. Preserve the earliest discovery time.
- Commit each new or changed article and its indexing job in one transaction. Each indexing job identifies the article and expected content hash. Step 4 must check that hash before committing index writes, so stale jobs cannot overwrite newer content. Acknowledge the fetch job only after the transaction commits. Repeated delivery must not duplicate the article or its indexing job.
- Include `traceparent` in fetch and indexing jobs now. Leave indexing jobs pending for step 4, with no placeholder consumer. Store the current article text so the index can be rebuilt without fetching pages again.

PR 1 proves atomic writes and repeatable ingestion. Retry policy, terminal-failure operations and automatic recovery after a hard kill are completed in PR 2.

### PR 2: Retries, failed jobs and crash recovery

- Configure Procrastinate retries with exponential backoff and jitter. Respect the fetcher's capped `Retry-After` pause. Scheduling retries must leave healthy feeds able to progress.
- Use Procrastinate jobs with status `failed` as the dead-letter store. Keep their source, payload, attempt count, original discovery time and trace context. Configure retention to preserve failed jobs. Reuse its native administration CLI to inspect and retry them. Retrying preserves the original discovery time and job history.
- Add project code only for a documented missing capability, such as durable error details that the library only exposes through logs. Use its APIs for job operations. Do not add a separate dead-letter queue, table or project CLI that duplicates existing features. Document the actual native commands and their experimental shell status in `docs/operations.md`.
- Recover jobs left running by a killed worker using Procrastinate's heartbeat and stalled-job APIs. Enable a recovery task; heartbeats alone do not requeue those jobs. A normal shutdown stops claiming jobs and drains running work. A forced stop leaves committed work recoverable.
- Add the saved-input replay and crash check. Include a crash after the article transaction commits but before the fetch job is acknowledged. Restarting may repeat execution; it must converge to the same current articles and required indexing jobs.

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
| `uv run --offline --no-sync python scripts/replay_ingestion.py --verify-restart` | PR 2 replays saved inputs, reruns them, kills the worker during another run and restarts it. All runs converge to the expected current article hashes and indexing jobs. Exercise commit before acknowledgement. Report recovery and drain time. |
| `docker compose up -d --wait`, then `docker compose exec worker news doctor` | PR 3 starts the documented stack without credentials or manual migrations. Restarts preserve stored articles and pending jobs. Resource caps are present. |
| `uv run --offline --no-sync pytest -q tests/integration/test_telemetry.py` | PR 3 exposes the expected metrics, linked traces and JSON logs in the local backend. A failing source can be followed through retries to its retained failed job. An unavailable exporter does not stop ingestion. |
| `make setup`, then `make check` | Every PR passes formatting, lint, strict types, offline tests and decision validation. Import rules cover the new storage and pipeline folders. |

Each PR updates its diagrams and operations guide. PR 1 adds the storage ER diagram and queue flow. PR 2 adds failure and recovery behavior. PR 3 adds deployment and telemetry flow diagrams. The README remains under 400 words.
