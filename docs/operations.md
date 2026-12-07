# Operations

How to run, configure and inspect the system. The README keeps only the quick start; every setting, port, query and runbook step lives here. Each PR that adds a setting or an operational step updates this page.

## First setup

Run once, when the repository is created:

1. Check that `GH_TOKEN="$(gh auth token --user pascally)" gh api user --jq .login` returns `pascally`, and that `git config user.email` returns its noreply address. Otherwise stop.
2. `make setup`, then `make check`: both pass.
3. Create the private repository `pascally/news-search-linkup` with no README or licence, add it as `origin`, commit everything on `main` as "Initial commit: scaffold, rules and project skills", and push.
4. Turn on automatic deletion of merged branches.

## Settings

| Variable | Default | Effect |
|---|---|---|
| `NEWS_LOG_LEVEL` | `INFO` | Log detail: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. An invalid value makes `news doctor` exit with an error that says how to fix it |
| `NEWS_FETCH_USER_AGENT` | `news-search/0.1 (+https://github.com/pascally)` | User-Agent header for every request and identity used to select robots rules |
| `NEWS_FETCH_PER_SITE` | `2` | Maximum active requests to one hostname |
| `NEWS_FETCH_TOTAL` | `8` | Maximum active requests across all hostnames |
| `NEWS_FETCH_TIMEOUT_SECONDS` | `10` | Deadline for each complete HTTP request, including connection, headers and body |
| `NEWS_FETCH_MAX_BYTES` | `5242880` | Maximum decoded bytes per response, or 5 MiB |
| `NEWS_FETCH_MAX_REDIRECTS` | `5` | Maximum redirect hops; zero disables redirects |
| `NEWS_FETCH_MIN_DELAY_SECONDS` | `1` | Minimum time between request starts to the same hostname |
| `NEWS_FETCH_MAX_RETRY_AFTER_SECONDS` | `300` | Maximum pause taken from one 429 or 503 response |
| `NEWS_ROBOTS_CACHE_SECONDS` | `86400` | Robots cache lifetime, at most 24 hours |
| `NEWS_EXTRACT_CONCURRENCY` | `2` | Maximum extraction jobs running in threads through one processor |

`.env.example` lists the settings with their defaults.

Fetch limits are provisional defaults, not measured capacity. Counts must be positive integers, except the redirect limit may be zero. Durations must be positive finite numbers. Invalid values make `news doctor` exit with a remedy. The library reads the environment through `load_config`; it does not load `.env` files itself.

## Health check

```sh
uv run news doctor
```

Prints JSON with the installed version, the loaded settings and the reachable services, and exits nonzero with a remedy when something is wrong.

## Services, ports and credentials

None yet: Postgres, the worker and local Grafana arrive with roadmap step 3.

## Inspecting the system

Step 1 parses saved feed responses offline. It adds no command, service or setting. Feed snapshots and their sources are listed in `tests/fixtures/feeds/README.md`.

For each parse, a parser problem or skipped entries produce one warning with the feed URL and all reasons. Usable entries are still returned. A response with no usable entries returns no items. A clean response produces no warning. There is no warning suppression across separate parses. JSON logs and trace IDs arrive with step 3.

Grafana queries, SQL inspection queries and recovery steps are added here by the PR that makes them possible.

## Polite fetching

Step 2's first PR adds a Fetcher library, not a running worker or a new CLI command. `open_fetcher` in `wiring/ingest.py` owns one HTTPX client and returns the Fetcher contract. Reuse that context for the worker lifetime so concurrent articles share site limits, robots rules and cooldowns. Step 3 will provide that worker.

`NEWS_FETCH_USER_AGENT` sets the complete User-Agent header. The default links to the repository owner's public GitHub profile, so publishers can identify the operator without access to this private repository. When running it yourself, set your crawler name and a public contact page that you maintain. Check that the page opens without signing in.

For example, set `NEWS_FETCH_USER_AGENT='my-news-bot/1.0 (+https://your-public-site/contact)'` with your own reachable URL. The value must contain printable ASCII characters on one line, with no leading or trailing whitespace. `news doctor` reports the loaded value or explains how to fix an invalid one. Pass `config.fetch_user_agent` as the `user_agent` keyword to `open_fetcher`. The same value identifies article requests, robots requests and redirect hops, and selects the matching robots rules.

Articles, robots requests and redirect hops all use the same gate. Waiting for site spacing or a cooldown holds no global request slot. An `asyncio.timeout` covers each network request through the final body chunk. Redirect hops each make a new request under the destination's policy.

Protego 0.7.0 parses robots rules. The cache is separate for each scheme, hostname and port. Missing robots files, HTTP 404 or 410, allow access. Other HTTP failures, network failures, invalid UTF-8 or an unsupported robots content type block the article. Robots responses must be `text/plain`; article responses must be `text/html` or `application/xhtml+xml`.

Cache age starts when the robots response arrives. The fetcher checks freshness again after waiting for a site or request slot. Protego parsing and permission checks run in threads, with at most `NEWS_FETCH_TOTAL` jobs at once. If that work outlasts the cache lifetime, the fetch fails with a cache reason. A cache lifetime too short for the site's required spacing also fails. Increase `NEWS_ROBOTS_CACHE_SECONDS`, within its 24-hour limit, to allow that spacing.

The longer of our configured minimum and a known `Crawl-delay` spaces requests. Cached crawl delays apply to robots refreshes too. Where several origins share one hostname, the longest known delay wins. A refreshed shorter delay applies after the previous spacing interval has ended.

A 429 or 503 can pause all new requests to that hostname through `Retry-After`. Seconds and HTTP dates are accepted. Past dates mean no extra pause. The configured maximum caps long pauses. An invalid value appears in the fetch failure. The fetcher makes one attempt; the worker owns retries.

`FetchError` carries the URL, reason and optional HTTP status. Each failed public fetch logs one warning naming its source. Cancellation releases network capacity and propagates to the caller. If robots work is already running in a thread, cancellation waits for it to finish before releasing its CPU slot. State is local to this fetcher instance; it is not preserved across restarts. JSON logging, traces and dead letters arrive with step 3.

## Article extraction

Step 2's second PR adds extraction functions and a callable made by `build_extractor(config.extract_concurrency, logger)`. Create that callable once and reuse it for all articles in a worker. It accepts a `FetchedPage` and its original `FeedItem`. The worker itself arrives in step 3.

`extract(page)` returns `ExtractedContent` with only the page's title, text, canonical URL and content hash. It accepts no feed item. After the thread returns, the bounded callable combines that content with the original `FeedItem` to build the `Article`.

Trafilatura 2.4.0 reads the saved HTML bytes without fetching other resources. It supplies the article text, title and metadata URL. Reader comments are disabled. The title can be absent, represented by `None`. Missing or blank article text raises `ExtractionError`. The bounded callable logs one warning with the page URL and reason, then propagates the failure.

The metadata URL is resolved against the final response URL. A missing or invalid HTTP or HTTPS URL falls back to that response URL. Fragments are removed and query strings are kept. Trafilatura can discard or normalize metadata before returning it; extraction uses its returned value rather than parsing the HTML again.

The content hash is SHA-256 of the title and full body, encoded together as UTF-8 JSON. Each field uses LF line endings and has surrounding whitespace trimmed. Interior spaces are kept. The returned `Article` retains the extracted text, feed URL and original discovery time. Its fields cannot be changed.

Extraction runs through `asyncio.to_thread`, so the event loop remains available and the calling context follows the work. The configured concurrency must be a positive integer. Cancellation waits for a running thread to finish before releasing its slot, including when cancelled again. Cancelling queued work starts no extraction. CPU and memory capacity remain unmeasured; the default is provisional.

Saved pages and their sources are in `tests/fixtures/pages/README.md`. Replaying them with a new processor produces the same articles and content keys. Storage, retries and the crash-and-restart worker check arrive in step 3.

## Storage and worker

Step 3 PR 1 adds `news migrate` and `news worker`. Procrastinate 3.12.0, Psycopg 3.3.9 and Alembic 1.20.1 are pinned. Alembic runs both the application migrations and Procrastinate's bundled migrations. A session advisory lock serializes migration commands. Queue migrations are irreversible; back up the database before upgrading it.

| Variable | Default | Effect |
|---|---|---|
| `NEWS_DATABASE_URL` | `postgresql://news:news@localhost:5432/news` | Storage and queue database |
| `NEWS_SEARCH_DATABASE_URL` | Main database URL | Separate URL reserved for the search process |
| `NEWS_FEED_URLS` | Empty | Comma-separated HTTP or HTTPS feed URLs; required by the worker |
| `NEWS_POLL_SECONDS` | `300` | Delay from a poll's start to its next scheduled job |
| `NEWS_WORKER_CONCURRENCY` | `8` | Maximum active polling and article jobs in this process |
| `NEWS_DB_TIMEOUT_SECONDS` | `10` | Connection, statement, lock and pool wait deadlines |

Limits are provisional. Counts are positive integers and durations are positive finite seconds. Configuration reports omit database userinfo, query parameters and fragments. `news doctor` still reports configuration only; database health checks and Compose arrive in PR 3.

For now, start an existing local Postgres database or use this disposable test service. Port 55432 avoids the usual local Postgres port. No account is needed.

```sh
docker run --name news-search-step3-test --rm -d \
  -e POSTGRES_PASSWORD=news -e POSTGRES_USER=news -e POSTGRES_DB=news \
  -p 127.0.0.1:55432:5432 postgres:18.3-alpine
export NEWS_DATABASE_URL=postgresql://news:news@localhost:55432/news
uv run news migrate
export NEWS_FEED_URLS=https://feeds.bbci.co.uk/news/world/rss.xml
uv run news worker
```

Migrations can be repeated. The worker refuses a missing or incompatible schema and gives a remedy. One worker consumes the `poll`, `fetch`, `index` and `maintenance` queues. Procrastinate and storage share one Psycopg connection pool for the worker lifetime, capped at worker concurrency plus two connections. Each storage operation commits or rolls back before returning its connection. Stop normally with Ctrl-C or SIGTERM to let Procrastinate drain running jobs. Startup and periodic recovery handle jobs left running after a hard kill.

Each feed has at most one waiting poll. Temporary failures reuse the current job through Procrastinate retries. Success or a terminal failure schedules the next cycle, including a permanent failure on the first attempt. The delay subtracts the current attempt's elapsed time, preserving the configured interval when the attempt finishes within it. A failed feed keeps polling. ETag and Last-Modified advance with discoveries and fetch jobs in one transaction. A 304 adds no discoveries but updates returned validators; absent headers keep their previous values. The same discovered URL never schedules a second fetch. Feed downloads share the existing robots cache, spacing, cooldowns, deadlines and decoded body cap. They also accept RSS, Atom, XML and plain text MIME types. A cross-origin redirect drops conditional headers.

Poll and fetch jobs use Procrastinate's mutex for the original hostname in their queued URL. At most one job for that hostname runs. Other jobs for it stay queued without occupying a job slot. A future poll does not block a ready article. Redirects use the destination's HTTP limits but retain the job's original hostname mutex. See the concurrency limits below.

Articles use the canonical URL as their unique key. Equal text hashes add no index job. Changed text replaces the current article and queues its expected hash in the same transaction. Completing the discovery in that transaction makes repeated fetch delivery harmless, even after another URL updates the article. The hash does not prevent the original page download.

Run `make check-integration` against local Postgres. Its default admin URL is `postgresql://news:news@localhost:55432/news`; override it with `NEWS_TEST_DATABASE_URL`. The test user must be able to create and drop temporary databases. The tests use saved feed and page responses through an HTTP mock, never publishers. CI starts the same Postgres image. Stop the disposable service with `docker stop news-search-step3-test` when finished.


## Worker concurrency

When a slot opens, the worker takes ready recovery jobs first, then index jobs, then poll and fetch jobs. This lets a stored article get its vector while older fetch jobs are still queued.

The limits answer three questions:

1. **May this job start?** Gate 1 shares work between sites. Procrastinate allows eight running jobs overall and one per original hostname. Each feed can have one waiting poll.
2. **May this request go out?** Gate 2 protects publishers. The fetcher allows two active requests per actual hostname and eight total. Spacing, `Retry-After` pauses and robots rules apply before a request starts.
3. **Can our machine take the work?** Gate 3 bounds local resources. At most two article extractions and one embedding run at once. Queue operations and storage share up to ten pooled database connections.

A job slot stays occupied while its handler awaits another limit. Awaiting frees the event loop so other tasks can run. It does not release the job slot.

| Limit | Default | When it is held |
|---|---|---|
| Procrastinate jobs | 8 | From claim through completion, including waits for HTTP, extraction and storage; poll, fetch, index and maintenance share these slots |
| Hostname execution mutex | 1 job per original hostname | Throughout a poll or fetch job; conflicting jobs stay queued before claiming |
| Feed queueing lock | 1 waiting poll per feed URL | While that poll waits in Postgres; it does not occupy a job slot |
| Fetcher requests | 2 per actual hostname, 8 total | During an admitted network request through its response body; includes robots downloads and redirect hops |
| HTTPX connections | 8 | Connections used by the shared HTTP client; independent of active job handlers |
| Article extraction | 2 | While extraction runs in a thread; waiting jobs still occupy job slots; cancellation keeps the extraction permit until its thread finishes |
| Article embedding | 1 | Runs in a thread, controlled by `NEWS_EMBED_CONCURRENCY`; waiting tasks keep their native job slots; cancellation keeps the permit until the thread finishes |
| Robots work | 1 refresh per origin, 8 CPU calls | A per-origin lock prevents duplicate robots downloads; a separate semaphore bounds parsing and permission checks in threads |
| Postgres pool | Up to 10 pooled connections | Borrowed for queue operations and storage reads or transactions; released before HTTP, extraction and embedding |

The pool maximum is `NEWS_WORKER_CONCURRENCY + 2`. The extra pooled connections are shared headroom, not reserved connections. Procrastinate's notification listener uses one additional standalone connection outside that pool.

Some limits overlap. The HTTPX connection pool mirrors the fetcher's eight-request total as a transport limit. For direct requests, the job's hostname mutex is stricter than the fetcher's per-site limit. Robots downloads and redirect hops still pass through the request limits. The limit of two matters when jobs for different original hostnames redirect to the same destination, including its robots file. It also protects direct concurrent callers of the fetcher. A request to the destination uses its own pacing, cooldown and request permits.

Waiting for HTTP admission holds neither a per-site nor a total HTTP permit. It still holds the enclosing job slot and original hostname mutex. Eight jobs waiting on eight paused hostnames can fill all eight job slots. Eight different original hosts redirecting to one paused destination can do the same. A healthy ninth job then stays queued even if no HTTP request is active. The ten-second request deadline begins after admission and does not bound that wait.

For this POC with a handful of feeds, keep that waiting behavior. The mitigation is to raise `NEWS_WORKER_CONCURRENCY` so jobs waiting on site pauses leave headroom for healthy sites. Keep `NEWS_FETCH_PER_SITE`, `NEWS_FETCH_TOTAL` and `NEWS_EXTRACT_CONCURRENCY` unchanged. The database pool maximum rises with job concurrency, and more jobs can retain downloaded pages. This mitigates saturation but does not guarantee a free slot for every possible mix of sites.

A retry scheduled for later in Postgres holds no job slot or execution mutex. Newly claimed jobs for that paused site can still wait inside the fetcher. Heartbeats run as background tasks. The recovery task needs a job slot, and its priority cannot preempt running handlers. The current scheduler therefore limits how many slots one original hostname can occupy. It does not guarantee healthy-site progress when every job slot is occupied.


## Retries and failed jobs

| Variable | Default | Effect |
|---|---|---|
| `NEWS_RETRY_ATTEMPTS` | `5` | Automatic attempt limit, including the first execution |
| `NEWS_RETRY_BASE_SECONDS` | `5` | Initial backoff window; it doubles after each failure |
| `NEWS_RETRY_MAX_SECONDS` | `300` | Maximum backoff window |
| `NEWS_STALLED_SECONDS` | `60` | Worker heartbeat age that permits recovery |

HTTP 408, 429 and 5xx responses, timeouts and connection failures can retry. Robots denials, other HTTP errors, unsupported content, oversized responses and empty extraction fail at once. Those jobs stay available for inspection and manual retry. Transient database connection, transaction rollback, overload and lock or statement timeout errors can retry too. Invalid credentials, invalid data and unknown errors fail without an automatic retry.

The retry delay is randomly chosen between half and all of the current backoff window. A 429 or 503 retry uses the longer of that delay and the remaining site pause. The pause has its own cap, `NEWS_FETCH_MAX_RETRY_AFTER_SECONDS`, and can exceed the backoff window. Queued retries persist across restarts and consume no active job slot. Counts must be positive integers and durations positive finite seconds. Unrepresentable durations and a stale threshold that rounds its heartbeat interval to zero fail with a remedy.

A fetch job first reads its discovery completion marker. If it is already complete, the job succeeds without downloading or extracting again. The transactional check in `Store.save` remains to protect concurrent deliveries. A missing discovery is an error.

Recovery runs at startup and once a minute. Its native priority is higher than ordinary ingestion jobs, so it is claimed at the next free slot instead of waiting behind an article backlog. A missing heartbeat or one older than the threshold makes its running jobs eligible. A live heartbeat protects long tasks. The heartbeat interval is the smaller of ten seconds and one third of the threshold. Normal termination drains active work. If the library's shutdown grace period expires, cancellation is retryable within the same attempt limit. Failed jobs are retained when that limit is exhausted.

Procrastinate's native `failed` jobs are the dead-letter store. `delete_jobs="never"` retains the jobs and their event history. Their payloads keep the source, original discovery time and traceparent. The exception traceback is in the worker logs, not the job table. Keep those logs, for example with `uv run news worker 2>>worker.log`; centralized telemetry arrives in PR 3.

Use the native Procrastinate administration shell through this small launcher. It opens an app with our settings without requiring a global client. It adds no job commands. Procrastinate marks this shell experimental; its version is pinned.

```sh
uv run python scripts/procrastinate_shell.py list_jobs status=failed details
uv run python scripts/procrastinate_shell.py retry 123
uv run python scripts/procrastinate_shell.py list_jobs id=123 details
uv run python scripts/procrastinate_shell.py
```

Replace 123 with the job ID. Retrying preserves its ID, payload and previous events. The native attempt counter is retained and increments at manual requeue as well as completion; after manual retries it is not an exact execution count. The automatic budget is not reset, so a manual retry of an exhausted job gets one additional execution. The native event table distinguishes automatic `deferred_for_retry` events from manual `retried` events.

## Saved-input restart check

```sh
uv run --offline --no-sync python scripts/replay_ingestion.py --verify-restart
```

This takes under five minutes on the development machine. It uses local Postgres at `NEWS_TEST_DATABASE_URL`, defaulting to the disposable service on port 55432. The database user must create and drop temporary databases. Every publisher response is supplied by an HTTP mock using saved fixtures. No public connection is made.

Each of three repetitions runs normal ingestion, SIGKILL and SIGTERM against separate temporary databases. The worker pauses after eight of sixteen article commits, before acknowledging that fetch job. The SIGKILL case restarts after an accelerated 0.5-second stale threshold. The SIGTERM case releases the paused job and verifies that it succeeds before exit, then restarts to finish the queued work. All cases compare canonical URLs and text hashes, pending index jobs, discovery times and counts after replaying the feed again. Indexing jobs remain pending.

Use `--runs 1` for the shorter CI check and `--output PATH` to save the JSON report. Recovery time runs from SIGKILL until the original job is requeued. Drain time runs from worker start, or restart in the interrupted cases, until all sixteen fetch jobs are acknowledged. This is a correctness check on a small synthetic corpus. The final scale and resource measurements remain in step 6.

## Compose and telemetry

From a fresh clone, run `make setup`, `make check`, then `docker compose up -d --wait --build`. The stack runs Postgres, migrations, the worker, the [search API](#search-api) and Grafana. The default feed is BBC World. The worker and API run as non-root users from the same application image.

Open [News ingestion](http://localhost:3000/d/news-ingestion) in Grafana for article outcomes, freshness, retries, dead letters, warnings and traces. Click a trace ID in a log to open its trace. Search records its own spans and duration histogram.

`docker compose exec worker news doctor` checks settings, database connectivity and the schema version. It returns JSON and exits nonzero with a remedy if a check fails. Passwords are removed from displayed URLs. A host process uses `NEWS_DATABASE_URL=postgresql://news:news@localhost:55432/news` to reach Compose's database.

| Setting | Default | Effect |
|---|---|---|
| `NEWS_OTLP_ENDPOINT` | Empty on the host | OTLP/HTTP destination; empty disables export. Compose uses `http://grafana:4318` |
| `NEWS_TELEMETRY_EXPORT_SECONDS` | `15` | Interval for span and log batches and metric exports. Tests use `1`. Values must be finite, at least `0.001` seconds and within the platform's thread-wait limit |
| `NEWS_POSTGRES_MEMORY` | `1536m` | Postgres container memory cap |
| `NEWS_POSTGRES_SHARED_BUFFERS` | `384MB` | Postgres page cache. The HNSW index took 195 MiB at 100,000 articles |
| `NEWS_WORKER_MEMORY` | `512m` | Worker and migration memory cap |
| `NEWS_WORKER_CPUS` | `1` | Worker and migration CPU quota; keep it at or below half the Docker cores |
| `NEWS_GRAFANA_MEMORY` | `1024m` | LGTM container memory cap |
| `NEWS_DB_PORT` | `55432` | Host loopback port for Postgres |
| `NEWS_GRAFANA_PORT` | `3000` | Host loopback port for Grafana |
| `NEWS_OTLP_PORT` | `4318` | Host loopback port for OTLP/HTTP |

Images and SDK packages are pinned. The LGTM image includes the collector, metrics, traces and logs backends. Its Go services use `GOMEMLIMIT=96MiB` and `GOGC=50` to encourage collection within the existing container budget. Grafana reporting and plugin preinstallation are disabled. Published ports bind only to loopback. Postgres and LGTM keep data in named volumes. `docker compose stop` preserves them. `docker compose down -v` deletes this project's volumes.

The worker starts when migrations finish. It does not depend on the telemetry backend being healthy. SDK batch exporters run away from ingestion, with a one-second network timeout and bounded queues. Failed exports log diagnostics and do not roll back articles. Telemetry can be lost when an exporter is unavailable or the worker is killed; Postgres jobs and articles remain the durable record.

Every poll and fetch consumer starts a new trace linked to its queued `traceparent`. Fetch jobs carry the discovery span's context. Index jobs carry the storage span's context. The stages are `fetch_feed`, `parse_feed`, `discover`, `fetch`, `extract` and `store`. Each `job.*` span also carries `job_id` and `attempt`. The attempt is Procrastinate's current counter plus one, so the first automatic attempt is `1`. Manual requeues retain and advance that counter, so it is not an exact execution count after manual retries. The trace ID distinguishes each execution.

Logs are JSON. They include trace and span IDs only when a valid span is active. Job failures also include source, job ID, attempt and outcome. Maintenance jobs have no source URL. Each polling attempt emits a summary or a source failure. The worker's retry policy supplies the same retry decision to queue scheduling, telemetry and the next-poll check.

Known limitation: tracing is kept at 100%, with no application sampling policy. This is the accepted choice for the POC. Step 6 must measure telemetry CPU, memory, export volume and disk growth under the scale replay. Step 7 revisits sampling using those results. Sampling separate job traces independently can remove a producer trace that another retained trace links to. Trace sampling also leaves log and metric volume unchanged.

The counters are `news_articles_total` with `outcome=stored|duplicate|failed`, `news_retries_total` and `news_dead_letters_total`. They describe outcomes observed by the worker. They are best-effort telemetry, not a transactional audit of queue state. Retained failed jobs and their native events remain the source of truth.

Useful queries in Grafana Explore:

- Metrics: `sum by (outcome) (news_articles_total)`, `sum by (task) (news_retries_total)`, `sum by (task) (news_dead_letters_total)`.
- Logs: `{service_name="news-worker"} | json | outcome="dead_letter"`. Add `| source="https://example.test/article"` to inspect one source.
- Traces: `{ resource.service.name = "news-worker" }`. Open a slow trace to compare its stage durations. Follow its link to the discovery trace.
- Job attempts: `{ span.task = "job.fetch" && span.job_id = 123 }`. Replace `123` with the job ID. Failure logs can be found with `{service_name="news-worker"} | json | job_id="123"`.

In the pinned LGTM 0.42.0 bundle, Grafana 13.3.2 calls span links **References**. Expand `job.fetch`, open **References**, and choose **View Linked Span**. This opens the polling trace beside the article trace. The article-to-discovery click path was verified with the saved-response replay.

### Offline stack verification

Use default ports and `NEWS_FEED_URLS=http://fixtures:8000/feed NEWS_TELEMETRY_EXPORT_SECONDS=1 docker compose --profile fixtures up -d --wait --build`. The extra fixture service serves saved feed and page responses on the Docker network. It makes no publisher requests. Then run `make check-integration` and `make check-stack`.

`make check-stack` runs three normal, three SIGKILL and three SIGTERM replays with telemetry enabled. It samples `anon` from each container's `memory.stat`, including the replay worker's children and health checks. It checks the CPU quota, memory caps, expected article URLs and hashes, indexing jobs, and article, pending-job and trace persistence after restarting Postgres and LGTM. Its JSON report defaults to the system temporary directory. These small-corpus checks do not establish throughput, freshness or final scale targets.


## Word and meaning indexes

Step 4 consumes the existing index queue with plain Procrastinate tasks. Postgres keeps the generated word index current on article writes. Each index task embeds the title followed by the body using the pinned MiniLM model. It retains at most 256 tokens and stores 384 numbers. Word and cosine-vector reads return separate ranked lists; the search API arrives in step 5.

Known limitation: the vector covers only the title and opening text that fit within 256 tokens. Meaning search can miss details later in an article. Word search covers the full article, but it does not guarantee a match for a paraphrase. This is accepted for the POC. Search quality has not yet been measured. Step 7 records a model with a longer input window or splitting articles into passages as possible improvements.

| Setting | Default | Meaning |
|---|---|---|
| `NEWS_MODEL_DIR` | `models/minilm` | Host model assets; the image includes this directory under `/app` |
| `NEWS_EMBED_THREADS` | `1` | ONNX Runtime CPU threads per model |
| `NEWS_EMBED_CONCURRENCY` | `1` | Concurrent inference calls sharing that model |

`make setup` downloads model files from one pinned revision and verifies their SHA-256 checksums. Docker builds prepare the same files. Inference uses only those local assets; runtime never downloads a model. `news doctor` checks assets and stored model/dimension compatibility without loading the model. Restore missing or changed files with `make setup`; rebuild an image to restore its baked assets.

The schema adds a word-search column that Postgres computes from the title and text, GIN and HNSW indexes, and nullable embedding metadata to `articles`. The content hash covers the title and full body. A changed hash clears the embedding and queues a replacement in the article transaction. Stale jobs skip work. Current embeddings skip inference, including after a crash between vector commit and native acknowledgement.

To rebuild, stop the worker, then run `docker compose run --rm --no-deps worker index rebuild`, and start the worker again. The command keeps articles, word search, discovery times and job history. It clears embeddings and queues one job per stored article in bounded pages. After queueing, it runs `ANALYZE procrastinate_jobs` so Postgres can plan claims using the new queue size. An interruption can leave some jobs queued. Rerun the command before restarting the worker. Duplicate jobs are safe. A model change needs this rebuild. A dimension change also needs a schema migration.

The queue becomes eligible for automatic analysis after changes exceed 25 rows plus 1% of its size. Postgres checks for eligible tables on its autovacuum schedule. [Postgres analyze settings](https://www.postgresql.org/docs/18/runtime-config-vacuum.html#GUC-AUTOVACUUM-ANALYZE-THRESHOLD)

Run `uv run --offline --no-sync python -m scripts.replay_indexing --verify-restart` for saved-response checks before vector writes and before acknowledgement. It uses disposable local databases, with three repetitions of normal, SIGKILL and SIGTERM for each checkpoint. The existing ingestion replay also waits for completed embeddings. Neither calls publishers.

Grafana now includes indexed article outcomes and feed-to-searchable delay, measured from stored `first_seen_at`. Each index attempt gets a separate trace linked to its queued producer context and carries the native job ID and attempt. `embed` and `index` spans name its two stages. Exporter outages can lose telemetry but do not prevent writes or job completion.

The [embedding benchmark](benchmarks.md#step-4-embedding-capacity-gate) reached 43.0 to 43.4 articles a second with the approved replay profile, without batching. Use `NEWS_WORKER_CPUS=3 NEWS_EMBED_CONCURRENCY=3` for both Compose and the benchmark on the measured 12-core host. The 512 MiB cap stays unchanged. The worker must stay at or below half the Docker cores, so that profile needs at least six cores available. Defaults are one CPU and one inference. CI uses these same defaults without a CPU override. This establishes embedding capacity, not the final end-to-end targets.


## Search API

`docker compose up -d --wait --build` also starts the API. Search with either entry point:

```sh
curl -G http://127.0.0.1:8000/search --data-urlencode 'q=Europa Clipper'
docker compose run --rm --no-deps api search "Europa Clipper"
```

Both return up to ten results with `title`, `url` and `first_seen_at`. An empty result is `[]`. An invalid query returns HTTP 422 or command exit code 2. A failed stage returns HTTP 500 or exit code 1. The API returns 503 as soon as its counter is full. The command line checks input before opening the database or loading the model. A valid query runs through the shared search pipeline.

Word search requires every normalized word in a plain query. Vector search supplies matches for paraphrases.

| Setting | Default | What it controls |
|---|---|---|
| `NEWS_API_PORT` | `8000` | Host port on the loopback interface |
| `NEWS_API_MEMORY` | `512m` | API container memory cap |
| `NEWS_SEARCH_CONCURRENCY` | `4` | Searches admitted at once in the API process |
| `NEWS_SEARCH_DATABASE_URL` | `NEWS_DATABASE_URL` | Database used for search reads and startup checks |

Compose points search at its Postgres service unless you set a search database URL. The pool checks each borrowed connection so the API can keep serving after Postgres restarts. The search pool uses `hnsw.ef_search=800` to explore the vector graph. Each vector query returns up to 50 candidates. The API loads the pinned model once. The embedding thread and concurrency settings apply independently in each process. Use `docker compose exec api news doctor --search` to check the search database and model. [Vector comparison](benchmarks.md#search-sanity-check-at-100000-articles)

In Grafana, find the search trace with `{ resource.service.name = "news-api" && name = "search" }`. Query `news_search_duration_seconds_count` or the histogram buckets for durations by outcome. The buckets include 100 ms and 200 ms, the two latency targets. Filter by `job="news-api"` for server latency. CLI searches report under `news-cli`. Rejected requests do not start a search trace. Stage failures are logged in the trace and clients receive a generic error.

`news eval` reads `eval/queries.csv` and `eval/baseline.json` from the repository directory. On the 100,000-article corpus the command passes at 17 hits out of 20. The integration test seeds the 36 saved articles through the worker and expects all 20 hits. [Evaluation corpus](../eval/README.md)

## Prepare the benchmark corpus

From the repository root, run one of these commands to create a new bundle directory. The cache command reads only local files. The other command requests the same byte ranges from the pinned Hugging Face revision.

```sh
uv run --offline --no-sync python -m scripts.prepare_corpus build/newswire-corpus \
  --cache ~/Documents/ChatGPT/datasets/newswire-cache
uv run --offline --no-sync python -m scripts.prepare_corpus build/newswire-corpus
```

The cache names use `YEAR_data_clean.json.START-END.raw`, where `END` is the first byte outside the file. The preparer checks each selected range and both expected URL lists against [`eval/newswire.json`](../eval/newswire.json). It reports a missing or changed range and publishes the bundle only after all checks pass.

The bundle contains `articles.sqlite`, the plan in `manifest.json`, and the ordered `bulk-urls.txt` and `steady-urls.txt` lists. It is generated under `build/` and stays outside Git. Newswire supplies a fixed sample from 1878 through 1930 under CC BY 4.0. The sample uses the first qualifying records in each pinned range. It prefers cleaned text and takes the first twelve words as a title. The 36 eval articles keep their saved titles, text and canonical URLs. [Newswire source and license](https://huggingface.co/datasets/dell-research-harvard/newswire)

To inspect the bundle locally, run:

```sh
uv run --offline --no-sync python -m scripts.serve_corpus build/newswire-corpus
curl -fsS http://127.0.0.1:8080/feeds/0.xml -o /tmp/newswire-feed.xml
```

Eight RSS feeds list the 100,000 bulk articles. Their links use `corpus-0` through `corpus-7` on port 8080. The benchmark will point those hostnames at the local server inside Compose, so the existing worker can treat them as eight sites. The 1,000 articles in `steady-urls.txt` have local pages and are reserved for the later timed release.

## Run the benchmark

With k6 v1.3.0 installed and the corpus prepared, run from the repository root:

```sh
uv run --offline --no-sync news bench --output build/step6-measurement.json
```

Allow 58 minutes from setup through cleanup. The command starts a disposable Compose project with fresh volumes and loopback ports. It gives the replay worker half the Docker cores, keeps the memory caps, and uses the frozen feeds on the local network. The first worker queues the bulk jobs through RSS. The runner analyzes the queue, then starts the regular worker. Both steps count toward the replay time. At two minutes it uses the drain rate to check whether there is time for recovery and the steady tests. An early stop saves a partial report and removes the benchmark stack.

If the replay completes, the command switches to the normal one-CPU worker, releases the reserved articles at the daily target rate and keeps five-minute polls. It rotates search caps of 1, 2 and 4 for three holds per cap. Server latency comes from the API histogram after removing warmup requests. The report also records 503s, other errors, missed sends, and how many articles became searchable during each hold. The freshness check polls for committed vectors once a second. The command samples process memory and records trace counts, Grafana CPU and Tempo disk use before and after the replay run.

### Repeat the search ramp on a retained index

Use the retained benchmark project and its mounted corpus and phase directories. Build the current app image as `news-search:bench`. Stop any worker using the 100k database. The commands below stop the API, copy the database and restart Postgres with empty shared buffers.

```sh
export NEWS_BENCH_CORPUS="$PWD/build/newswire-corpus"
export NEWS_BENCH_PHASE="$PWD/build/pr10-search-phase"
bench_compose() {
  docker compose --env-file /dev/null -p news-pr10-search -f compose.yaml -f compose.bench.yaml "$@"
}
bench_compose stop api
bench_compose exec -T postgres createdb -U news -T news news_ramp
bench_compose up -d --wait --no-deps --force-recreate postgres
uv run --offline --no-sync python -m scripts.bench_search_ramp \
  --project news-pr10-search --corpus "$NEWS_BENCH_CORPUS" \
  --phase "$NEWS_BENCH_PHASE" --database news_ramp \
  --output build/search-ramp.json
bench_compose up -d --wait --no-deps --force-recreate api
```

The runner starts a fresh API without a search warmup and times 20 seconds at each rate. The one-CPU worker polls every five seconds so each hold overlaps new embeddings from the paced feed. The runner stops that worker when the ramp ends. The last Compose command points the API back at the frozen index.
