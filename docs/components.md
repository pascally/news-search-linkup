# Components

Each stage sits behind a module or a contract, so a component can be replaced without touching the others. Choices are made by comparing one or two options, not by prototypes. The last column is the scaling path: what breaks first, and what replaces it. Thresholds are rough orders of magnitude, not measurements.

| Stage | Choice | Main alternative | Why this one | Switch when |
|---|---|---|---|---|
| Discovery | RSS and Atom feeds through `feedparser` 6.0.14 | A standard-library XML parser | Handles both formats and recovers entries from damaged feeds. We keep valid links and combine parser and skip reasons into one warning per parse. | Feeds miss sections: add news sitemaps (below) |
| Fetch | `httpx`, async, with a limit per site | Scrapy | Both need custom robots and cooldown policies; HTTPX avoids crawler integration. | Broader crawling features remove more code than their integration adds |
| Extraction | `trafilatura` 2.4.0 | Per-site parsers | Extracts text and metadata without a parser for each site's HTML; saved pages check its output. | A key site extracts badly |
| Queue and storage | Postgres, Procrastinate and Psycopg | Hand-written `SKIP LOCKED` queue | Approved for step 3. Reuses scheduling, job claims, retries and failed-job operations in the same data service. | Library transactions or failure handling cannot meet the crash checks |
| Index | Postgres full-text + pgvector | OpenSearch | No extra service; hybrid search in one database | Several million articles, or a need for BM25, analyzers or sharding |
| Embeddings | Approved: `all-MiniLM-L6-v2` through FastEmbed and local ONNX Runtime | `sentence-transformers` with PyTorch; hand-written ONNX loading | Avoids PyTorch's larger runtime under the 512 MiB cap and code for tokenization and pooling. Measured about 6.4 articles/s at the former 0.5 CPU setting, 43/s on the replay profile, and 390 MiB peak for the worker. [Measurements](benchmarks.md#step-4-embedding-capacity-gate). | The known-item check fails, or multilingual search requires re-embedding |
| Ranking | Rank fusion only | A small cross-encoder reranking the top results | No second model run on each search, no training data; relevance is not a target | Relevance becomes a goal: add a reranker in `rank/`, then learning to rank once click data exists |
| API | FastAPI 0.165.2 with Uvicorn 0.55.0 | A standard-library HTTP server with routing and validation written here | Reuses HTTP serving and validation; one process keeps one model and one admission counter | Step 6 shows the single process cannot meet the search targets |
| Observability | OpenTelemetry + local Grafana (all-in-one image) | Grafana Cloud | Runs locally, no account | The project is deployed |

Postgres plays three roles here: article store, queue and index. Each role is behind its own module or contract, so each can move to a dedicated service on its own.

Postgres full-text ranking is not BM25. If ranking quality becomes a goal, the index contract allows OpenSearch, or a BM25 extension for Postgres, without changing the other stages.

## What is built now so scaling stays open

| Seam, built now | Lets you later | Cost now |
|---|---|---|
| Indexing is its own step, fed by its own queue | Add index workers, rebuild the index, or run a second engine beside Postgres while migrating | One more job type |
| The embedder takes a batch of texts | Move embedding to batched or GPU serving | Each task passes one article today; batching needs no contract change |
| Search reads through its own database URL | Point search at a read replica | One setting |

Everything else in the "Switch when" column is written down, not built.

## Components for step 5

Use the approved FastAPI and Uvicorn base packages. Both versions are pinned. About 80 to 140 lines for routes, request validation and server wiring replace an estimated 180 to 280 lines around a standard-library HTTP server. These are estimates, not measurements. Reconsider if measured API memory cannot fit 512 MiB.

Reuse the existing embedder, index, database pool, thread helper and telemetry. The CLI calls the same search pipeline directly. Reciprocal rank fusion and the admission counter need only a few lines each; they need no new dependency. Smarter overload handling stays in step 7.

## Discovery options compared

`feedparser` handles format differences, encoding and recovery. A standard-library XML parser would need separate RSS and Atom handling plus recovery code. We use `feedparser` and check its recovered URLs. The parser reports problems through its `bozo` flag and `bozo_exception` reason. A flag does not mean every entry is unusable.

`feedparser` has no type annotations. Its plain import in `collect/rss.py` has one local `import-untyped` exception, approved in PR review. The cast stays at that boundary. Links are checked before they become `FeedItem` values. The rest of the application uses the typed `Source` contract.

For 100 publishers averaging 50 new articles a day each. Every option still fetches each article page; this compares only how new links are found.

| Option | Delay to discovery | Requests a day for discovery | Build effort | Why not now |
|---|---|---|---|---|
| **RSS feeds (chosen)** | Feed delay plus the polling interval | About 28,800 at one poll every 5 min | Under 2 hours | — |
| News sitemaps | Sitemap delay plus the polling interval | About 28,800 | 1–2 hours | First extension, if feeds miss sections |
| GDELT | Median about 2 hours, p95 about 20 hours, from publication to GDELT's file ([study, appendix D](https://arxiv.org/abs/2611.11316)) | 192 | 1–3 hours | Too slow for the freshness target; uneven sources |
| Link-following crawler | Minutes for front pages; deeper pages late or never | 144,000 or more | 6–12 hours | Frontier, politeness and trap handling: months of work at scale |

Every option must respect `robots.txt`, publisher terms and per-site rate limits. Finding a link grants no right to reuse the article.

## Fetch options for spec 002

HTTPX 0.29.0 sends requests; Protego 0.7.0 parses robots rules.
Both options need our code for robots cache expiry, request spacing and site cooldowns.
The [decision log](decisions.tsv) keeps the Scrapy comparison evidence and size estimates.

## Extraction for spec 002

Trafilatura's `bare_extraction` returns text and metadata together. We enable metadata and disable reader comments. Plain functions validate the returned URL and hash the title and full body. `extract(page)` returns page-derived content; wiring adds the feed context. Per-site parsers would need separate selectors and maintenance for every publisher. No extraction accuracy or throughput benchmark is claimed here.

`build_extractor` in wiring runs these functions through `asyncio.to_thread`. Each returned callable shares one concurrency limit across its calls. Reuse it for the worker lifetime. Extraction has no second implementation or new protocol.

## Components for step 3

Procrastinate, Psycopg and Alembic are approved in [spec 003](specs/003-ingestion-worker.md). The adapter estimates below count production Python only, excluding tests, migration SQL and shared feed/article logic. The spec separately estimates all hand-written lines outside tests for each PR, including SQL, configuration, scripts and docs. No performance or memory result is implied.

| Job | Approved component | Hand-written alternative | Estimated code to own | Why this choice; cost and switch point |
|---|---|---|---|---|
| Durable jobs and scheduling | Procrastinate with Psycopg | Psycopg with `FOR UPDATE SKIP LOCKED`, scheduling, retries and recovery written here | Library adapter and policies: 200–350 lines across PRs 1 and 2. Hand-written queue: 500–800 lines. | Reuses job claims, scheduling, retries, failed-job operations and heartbeats without another service. We still own atomic application writes, recovery scheduling and missing source/error context. Reconsider if library transactions or failure handling cannot meet the crash checks. |
| Schema migrations | Alembic with Procrastinate's bundled migrations | A SQL-file runner with its own version table and locking | Alembic setup and commands: 60–120 lines. Hand-written runner: 150–250 lines. | Shares a migration command for application and queue tables. Adds SQLAlchemy for migration tooling; runtime article storage stays plain Psycopg SQL. Add migration locking. Reconsider if the integration requires more custom lifecycle code than it removes. |

Procrastinate documents [deferral on an application-owned transaction](https://procrastinate.readthedocs.io/en/stable/howto/production/external_connection.html), which lets an article and its indexing job commit together. Its [stalled-job guide](https://procrastinate.readthedocs.io/en/stable/howto/production/retry_stalled_jobs.html) requires explicit recovery after a hard kill. The [Alembic integration](https://procrastinate.readthedocs.io/en/stable/changelog.html) includes queue migrations, and [Alembic supports transactional PostgreSQL migrations](https://github.com/sqlalchemy/alembic).

Use Procrastinate's retained failed jobs as the dead-letter store. Its [administration shell and Python API](https://procrastinate.readthedocs.io/en/stable/howto/production/monitoring.html) provide inspection and job actions. [Manual retry](https://procrastinate.readthedocs.io/en/stable/howto/advanced/retry.html#retry-a-job-manually) preserves event history. Configure [retention](https://procrastinate.readthedocs.io/en/stable/howto/production/delete_finished_jobs.html) to keep failed jobs. Project code covers only a verified gap, such as retaining error details alongside the source and trace context.

PR 2 uses Procrastinate 3.12's retry extension point for a doubling backoff window, a cap and jitter. Its built-in strategy lacks that combination. Startup and minute-based recovery call its stalled-job APIs. Native retry coalesces a stalled poll with an already queued successor, so project code does not cancel or replace those jobs. A small middleware keeps cancelled tasks eligible for the native failed-job workflow, whose retry operation does not accept aborted jobs.

Only transient failures get automatic retries. Permanent fetch and extraction failures remain native failed jobs on their first attempt. Before fetching, the handler reads the discovery's completion marker by its primary key. This adds one query per job but avoids another publisher request after a crash between commit and acknowledgement. It also lets a completed job succeed when the publisher has since become unavailable. Checking only during `save` would repeat that request and extraction. Keep the transactional check as well, since concurrent deliveries can both pass the early read.

The native administration shell is experimental. `scripts/procrastinate_shell.py` only supplies a configured app and invokes that shell; it defines no job commands. This avoids a global client, which the library's dotted-app launcher would otherwise require. Job errors remain in native logs, with no separate error table. PR 3 adds log collection.

Article storage keeps one current row per canonical URL. The content hash detects changes; history is not stored. Article updates and indexing-job insertion share a transaction. Indexing jobs carry the expected hash so the consumer can reject stale work before committing.

For PR 3, keep the already planned OpenTelemetry and local Grafana choice. The [LGTM development image](https://grafana.com/docs/opentelemetry/docker-lgtm/) packages the local telemetry backends. Its memory use under our replay is still to be checked against the existing 1 GB cap.

## Search load: what one machine holds

### Compose and telemetry implementation

Use the OpenTelemetry Python SDK and its OTLP/HTTP exporter, both pinned at 1.46.1. The rejected alternative is hand-written exporters, trace propagation and buffering, roughly 200–350 additional lines. The SDK supplies bounded batches, network deadlines and background export. A small stdlib logging handler forwards the project's JSON records to its logs API. Providers belong to a worker lifetime, so tests and restarts do not replace global SDK providers. Reconsider the exporter if measured loss or export overhead prevents meeting the targets.

Keep the approved `grafana/otel-lgtm` development bundle, pinned at 0.42.0 and an image digest. Separate collector, metrics, tracing, logging and Grafana containers would add service configuration and resource management without helping this local POC. A single volume preserves telemetry; provisioned data sources and a dashboard make the first run usable. Locality, health checks and memory measurements are checked by `scripts/check_stack.py`. A production monitoring deployment remains outside this take-home.

## Components for step 4

FastEmbed, pgvector and [spec 004](specs/004-embeddings-index.md) are approved. Choose the fewest moving parts that meet the targets, in one PR. Estimates below count production Python, excluding tests, model files, SQL, scripts and docs. The spec estimates all hand-written files at 800 to 1,100 lines outside tests.

| Job | Choice | Alternative | Code to own and tradeoff |
|---|---|---|---|
| Local embeddings | FastEmbed with ONNX Runtime and the planned MiniLM model | Direct ONNX Runtime with tokenization, pooling, normalization and model loading written here | Wrapper and asset checks: 100 to 180 lines, against 250 to 400. FastEmbed owns model-specific encoding. Reconsider if packaging or measured resource use cannot meet our budgets. |
| Word and vector retrieval | Generated `tsvector` and GIN index on `articles`, plus pgvector and its Psycopg adapter | Python-maintained search rows, or OpenSearch | Adapter and retrieval: 140 to 220 lines, plus SQL. Postgres maintains word search with no Python job; OpenSearch adds a service. Reconsider at the index switch points above. |
| Vector processing | One native Procrastinate task per existing index job; commit the vector before native acknowledgement | A batch loop and custom SQL completion adapter | Task and wiring: 60 to 100 lines, against the previous 180 to 300 for custom orchestration. Reuse retries and recovery. A crash can repeat the task; current-vector and hash checks make that safe. Consider batching only after the single-article benchmark misses 30 articles a second under the existing CPU cap. |

Postgres documents [stored generated word-search columns and GIN indexes](https://www.postgresql.org/docs/18/textsearch-tables.html). Use explicit English normalization of the title and text, with an empty string for a null title. Inserts and updates keep the search column current even outside Python. In step 4, embed the title followed by the body and hash both together for new saves. Existing hashes stay unchanged until a later save re-embeds once. Clear an old vector in the article update transaction when either input changes.

[FastEmbed's model table](https://qdrant.github.io/fastembed/examples/Supported_Models/) lists MiniLM with 384 dimensions and a 256-token input limit. Its [package](https://pypi.org/project/fastembed/) supports Python 3.14; verify compatible wheels and pin the actual model files during implementation. It is a library and requires no Qdrant service. Model size is not a measurement of worker memory.

[pgvector](https://github.com/pgvector/pgvector) supplies cosine search and HNSW. Its [Python adapter](https://github.com/pgvector/pgvector-python#psycopg-3) integrates with the existing Psycopg pool. Keep Postgres major version 18 and verify that existing volumes survive adding the extension.

At 100,000 articles, HNSW 200 and 400 each found 15 of 20 known items. HNSW 800 found 17 and met the latency target. Exact search found 18 and exceeded 200 ms p95. Use HNSW 800. [Search comparison](benchmarks.md#search-sanity-check-at-100000-articles)

Procrastinate acknowledges the task after its handler returns. Keep that normal path. A committed vector and its job acknowledgement use separate transactions, as article storage and fetch acknowledgement already do. This replaces the earlier proposal for atomic index writes and job completion. The generated word-search column needs no acknowledgement at all.

The approved replay measurement uses 3 CPUs and 3 concurrent single-article calls on the 12-core Docker host. It reached 43.0 to 43.4 articles a second within 512 MiB. Keep native per-article jobs; no batching coordinator is needed. Defaults are one inference and one CPU; CI uses the same CPU setting as Compose. See the [runs and limits](benchmarks.md#step-4-embedding-capacity-gate).

## Components for step 6

| Need | Choice | Alternative | Why |
|---|---|---|---|
| Saved corpus | Pinned Newswire byte ranges and one local SQLite file | Download whole yearly files and save one HTML file per article | The same small manifest works with the local cache or Hugging Face. SQLite keeps the text in one file and lets the local server read one page at a time. |
| Search load | Approved k6 | A Python request driver | k6 can schedule requests at a fixed rate while responses slow down and report missed sends. |
