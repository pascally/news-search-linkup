# Architecture

The Linkup take-home asks for ranked news results for a text query. The backend focuses on getting fresh articles into the index, returning results with predictable latency, and exposing failures through traces. See the [targets](../AGENTS.md#targets) and the [components](components.md).

The diagrams describe the system. A PR that changes a type, table or flow updates its diagram. A diagram marked *planned* shows a future step.

## Context (planned)

What the system talks to.

```mermaid
flowchart LR
    publishers["Publishers<br/>RSS feeds and article pages"]
    client["API client"]
    subgraph system["news-search (one image, two processes)"]
        worker["Ingestion worker"]
        api["Search API"]
    end
    pg[("Postgres<br/>articles, queue, index")]
    obs["Local Grafana<br/>traces, metrics, logs"]

    worker -->|polls feeds, fetches pages| publishers
    worker --> pg
    client --> api
    api --> pg
    worker -.-> obs
    api -.-> obs
```

## Planned data flow

```mermaid
flowchart LR
    subgraph write[Write process]
        Discover[RSS discovery]
        Fetch[Fetch]
        Extract[Extract and canonicalize]
        Dedup[Deduplicate]
        EmbedArticle[Embed one article]
        Fetch --> Extract --> Dedup
    end

    subgraph postgres[Postgres]
        Queue[Fetch queue]
        Articles[Article store]
        IndexQueue[Index queue]
        Index[Lexical and vector index]
    end

    subgraph read[Read process]
        API[Search API]
        Parse[Parse query]
        EmbedQuery[Embed locally]
        Rank[Fuse by rank]
        Results[Ranked articles]
        API --> Parse --> EmbedQuery
        Rank --> Results
    end

    Discover --> Queue --> Fetch
    Dedup --> Articles
    Dedup -->|same transaction| IndexQueue
    IndexQueue --> EmbedArticle --> Index
    Articles -. Index rebuild .-> IndexQueue
    EmbedQuery --> Index -->|Two ordered candidate lists| Rank
```

## Ingesting one article (planned)

```mermaid
sequenceDiagram
    participant Pub as Publisher
    participant Poll as Poller
    participant Q as Fetch queue
    participant W as Worker
    participant DB as Postgres articles
    participant IQ as Index queue
    participant I as Index consumer

    Poll->>Pub: GET feed (every 5 min, conditional request)
    Pub-->>Poll: feed bytes
    Poll->>Poll: discover items, record first-seen time
    Poll->>Q: enqueue new links with first-seen time and traceparent
    W->>Q: claim a job
    W->>Pub: GET article page (limit per site, timeout)
    alt page fetched
        W->>W: extract text, canonical URL, dedup key
        W->>DB: upsert article (idempotent)
        W->>IQ: enqueue an index job, in the same transaction
    else failure
        W->>Q: retry with backoff, then dead letter with the error
    end
    Note over DB: Generated word index changes with the article
    I->>IQ: claim one index job
    I->>I: embed title followed by body locally
    I->>DB: conditional vector update for article ID and expected hash
    DB-->>I: commit
    I->>I: record feed-to-searchable delay
    I->>IQ: acknowledge after commit
```

## One search request

The API admits up to four concurrent searches by default. The command line calls the same pipeline directly. Search opens its own database pool and loads one local model per process.

```mermaid
sequenceDiagram
    participant C as Client
    box rgb(225,245,238) New in step 5
        participant A as API
        participant S as Search pipeline
    end
    participant E as Local embedder
    participant P as Postgres
    C->>A: GET /search?q=...
    alt counter full
        A-->>C: 503 immediately
    else slot available
        A->>S: Check and trim query
        S->>E: Embed query in a thread
        E-->>S: Query vector
        S->>P: Read up to 50 word matches ranked by Postgres
        S->>P: Read up to 50 nearest vectors
        S->>S: Merge by rank and keep ten IDs
        S->>P: Load title, URL and first-seen time in one read
        S-->>A: Ordered hits
        A-->>C: JSON results
        Note over A: Every exit returns the slot
    end
```

Search uses frozen `Query` and `Hit` values and reuses the step 4 contracts. One trace covers parsing, embedding, both reads, fusion and loading fields. The duration histogram reports the outcome of pipeline calls.

## Benchmark corpus

The preparation script checks pinned Newswire byte ranges and the saved eval articles before publishing one local bundle. The server reads it to return RSS and HTML pages.

```mermaid
flowchart LR
    Source["Local cache or Hugging Face"] --> Prepare["Check bytes and prepare corpus"]
    Eval["Saved eval articles"] --> Prepare
    Prepare --> Bundle[("SQLite bundle and expected URLs")]
    Bundle --> Serve["Local RSS feeds and article pages"]
    classDef added fill:#E1F5EE,stroke:#0F6E56
    class Prepare,Bundle,Serve added
```

## Benchmark run

`news bench` runs the real services in a disposable Compose project. The first worker polls the bulk feeds, then Postgres refreshes its queue statistics. The replay clock covers both steps. The regular worker drains the queue and tests recovery. The steady pass releases fresh articles through RSS while k6 sends searches.

The shorter search ramp starts from a copy of the saved 100,000-article database. Restart Postgres before the run to clear its shared buffers. The runner starts the API without a warmup query and indexes paced RSS arrivals during the ramp. [Runbook](operations.md#repeat-the-search-ramp-on-a-retained-index)

```mermaid
flowchart LR
    Bundle["Frozen corpus"] --> Poll["Poll bulk RSS feeds"]
    Poll --> Analyze["Refresh queue statistics"]
    Analyze --> Replay["Start fetching and indexing"]
    Replay --> Gate{"Replay fits the time budget"}
    Replay -->|worker exits| Report["Save results and remove test stack"]
    Gate -->|yes| Recover["Test restart and finish replay"]
    Recover --> Steady["Steady RSS, freshness and k6 searches"]
    Gate -->|no| Report
    Steady --> Report
    Copy["Copy the saved 100k database"] --> Cold["Restart Postgres"]
    Cold --> Ramp["Run paced RSS and cold k6 ramp"]
    Ramp --> Save["Save each search hold"]
    classDef added fill:#E1F5EE,stroke:#0F6E56
    class Poll,Analyze,Replay,Gate,Recover,Steady,Report,Copy,Cold,Ramp,Save added
```

## Data model

Step 1 adds the types below. Green marks what this step builds. Tables arrive in step 3.

```mermaid
classDiagram
    class FeedItem {
        <<frozen dataclass>>
        +str url
        +str feed_url
        +datetime first_seen_at
    }
    class Source {
        <<Protocol>>
        +parse(content, feed_url, first_seen_at) tuple~FeedItem~
    }
    class RssSource {
        +Logger logger
        +parse(content, feed_url, first_seen_at) tuple~FeedItem~
    }
    Source <|.. RssSource
    Source --> FeedItem : returns
    RssSource --> FeedItem : creates
    style FeedItem fill:#E1F5EE,stroke:#0F6E56
    style Source fill:#E1F5EE,stroke:#0F6E56
    style RssSource fill:#E1F5EE,stroke:#0F6E56
```

`Source.parse` takes response bytes and two keyword arguments, `feed_url` and `first_seen_at`. The caller supplies the discovery time in UTC. An in-memory stream stops `feedparser` from treating the bytes as a filename. The parser does no file or network I/O and keeps no state between calls. It returns an immutable tuple of immutable items. Step 3 will preserve the first discovery time across polls and restarts.

The URL check runs on links returned by `feedparser`, which may normalize their syntax. It accepts HTTP and HTTPS links with a host and a valid port. It rejects whitespace and control characters. It does not canonicalize URLs or deduplicate articles.

```mermaid
sequenceDiagram
    participant C as Caller
    box rgb(225,245,238) New in step 1
        participant S as RssSource
    end
    participant P as feedparser
    participant L as Injected logger
    C->>S: parse(response bytes, feed URL, UTC discovery time)
    S->>P: parse response through in-memory stream
    P-->>S: entries and any parser problem
    S->>S: keep valid HTTP(S) links, collect skip reasons
    opt parser problem or skipped entries
        S->>L: one warning with feed URL and every reason
    end
    S-->>C: tuple of FeedItems, possibly empty
```

The parser keeps usable entries even when the feed has a parsing problem. A response with no usable entries returns an empty tuple. Each parse logs at most one warning. A clean parse logs none. The injected logger uses the application's logging configuration. JSON logs and trace IDs arrive with telemetry in step 3.

## Fetching one article, built in step 2 PR 1

Green types were added in step 2 PR 1. `FetchedPage` is the HTTP result. Article extraction is described below. Settings are immutable values parsed at the configuration edge.

```mermaid
classDiagram
    class Fetcher {
        <<Protocol>>
        +fetch(url) FetchedPage
    }
    class HttpFetcher {
        +fetch(url) FetchedPage
        +fetch_feed(url, etag, last_modified) FetchedFeed
        +retry_after_seconds(url) float
    }
    class FetchedPage {
        <<frozen dataclass>>
        +str url
        +bytes content
    }
    class FetchedFeed {
        <<frozen dataclass>>
        +str url
        +bytes content
        +int status
        +str? etag
        +str? last_modified
    }
    class FetchLimits {
        <<frozen dataclass>>
    }
    class Config {
        <<frozen dataclass>>
        +str log_level
        +str fetch_user_agent
        +FetchLimits fetch
        +int extract_concurrency
    }
    class FetchError {
        +str url
        +str reason
        +int? status_code
    }
    Fetcher <|.. HttpFetcher
    HttpFetcher --> FetchLimits : receives
    Config --> FetchLimits : contains
    Fetcher --> FetchedPage : returns
    HttpFetcher --> FetchedFeed : returns from feed download
    Fetcher --> FetchError : raises
    style Fetcher fill:#E1F5EE,stroke:#0F6E56
    style HttpFetcher fill:#E1F5EE,stroke:#0F6E56
    style FetchedPage fill:#E1F5EE,stroke:#0F6E56
    style FetchedFeed fill:#E1F5EE,stroke:#0F6E56
    style FetchLimits fill:#E1F5EE,stroke:#0F6E56
    style Config fill:#E1F5EE,stroke:#0F6E56
    style FetchError fill:#E1F5EE,stroke:#0F6E56
```

```mermaid
sequenceDiagram
    participant C as Caller
    box rgb(225,245,238) New in step 2 PR 1
        participant F as HttpFetcher
    end
    participant P as Publisher
    C->>F: fetch(article URL)
    loop initial URL, then redirects only
        loop until admitted with fresh robots permission
            opt robots cache missing or expired for this origin
                F->>F: wait for site spacing, cooldown and capacity
                F->>P: GET robots.txt under whole-request deadline
                P-->>F: robots response
                F->>F: release capacity, parse in a bounded thread, cache rules
            end
            F->>F: check robots permission in a bounded thread
            F->>F: wait without a request slot if time or capacity is unavailable
            F->>F: recheck cache freshness before reserving capacity
        end
        F->>P: GET article under whole-request deadline
        P-->>F: status and headers
        alt 429 or 503
            F->>F: record capped Retry-After pause and fail
        else redirect
            F->>F: validate next URL
        else successful HTML
            P-->>F: body chunks
            F->>F: enforce decoded body cap
        end
        F->>F: release capacity, including on failure or cancellation
        Note over F: Any failure ends this fetch without retrying
    end
    F-->>C: FetchedPage or FetchError
```

The cache key includes scheme, hostname and port. Admission state is shared by hostname, so robots requests and redirect hops obey the same pacing and pauses as articles. Waiting for time or capacity does not increment the global active count. The deadline begins after admission and covers connection, headers and the full body of one HTTP request. Each redirect hop is a separate request.

Each internal download has an explicit kind: `article`, `robots` or `feed`. That kind selects content types and whether a 304 is accepted. Conditional headers are separate request data. An empty header dictionary does not change the download kind.

Missing robots files are cached as empty rules. Other robots failures block the article. The longest known crawl delay for a hostname applies, including during robots refreshes. Cooldowns never shrink when another in-flight response asks for a shorter pause. All this state lives in one fetcher instance and disappears on restart. The worker and durable retries arrive in step 3.

Robots freshness is checked again after every wait. Cache age starts when the robots response arrives. Parsing and permission checks run through `asyncio.to_thread`, with at most `NEWS_FETCH_TOTAL` jobs at once. Cancelling one waits for its thread to finish before releasing that CPU slot. If rules expire during this work, or required spacing is longer than their remaining lifetime, the fetch fails with a cache reason. It never uses expired permission or refreshes forever.

`wiring/ingest.py` selects the HTTP implementation and owns the client lifetime. Its caller supplies `config.fetch_user_agent`, which identifies every request and selects robots rules. The default contact URL points to the owner's public profile. Stages can import their own contract and the shared model. Only wiring and tests import contract implementations. The durable worker arrives in step 3.

## Extracting one article, built in step 2 PR 2

Green marks the new types and processing functions. `ExtractedContent` contains only data from the page. Wiring adds the feed URL and discovery time from the original `FeedItem` to build the `Article`. The title can be absent. Article text is required.

```mermaid
classDiagram
    class ExtractedContent {
        <<frozen dataclass>>
        +str? title
        +str text
        +str canonical_url
        +str content_hash
    }
    class Article {
        <<frozen dataclass>>
        +str? title
        +str text
        +str canonical_url
        +str content_hash
        +str feed_url
        +datetime first_seen_at
    }
    class Processing {
        <<plain functions>>
        +extract(page) ExtractedContent
        +canonical_url(metadata_url, final_url) str
        +content_hash(title, text) str
    }
    class Wiring {
        <<functions>>
        +build_extractor(concurrency, logger) Callable
    }
    FetchedPage --> Processing : HTML and final URL
    Processing --> ExtractedContent : returns
    ExtractedContent --> Wiring : page content
    FeedItem --> Wiring : discovery context
    Wiring --> Article : builds
    style ExtractedContent fill:#E1F5EE,stroke:#0F6E56
    style Article fill:#E1F5EE,stroke:#0F6E56
    style Processing fill:#E1F5EE,stroke:#0F6E56
    style Wiring fill:#E1F5EE,stroke:#0F6E56
```

```mermaid
sequenceDiagram
    participant C as Caller
    box rgb(225,245,238) New in step 2 PR 2
        participant B as Bounded callable from wiring
        participant E as Extraction functions in a thread
    end
    participant T as Trafilatura
    C->>B: FetchedPage and original FeedItem
    B->>B: wait for an extraction slot
    B->>E: asyncio.to_thread with page and caller context
    E->>T: HTML bytes, metadata enabled, comments disabled
    T-->>E: text, title and metadata URL
    alt usable text
        E->>E: validate URL, fall back to final URL, strip fragment
        E->>E: hash title and full body after line-ending and outer-whitespace normalization
        E-->>B: frozen ExtractedContent from page
        B->>B: combine content with original FeedItem
        B-->>C: Article
    else no usable text
        E-->>B: ExtractionError with page URL
        B->>B: log warning with source and reason
        B-->>C: ExtractionError
    end
    Note over B,E: release slot after the thread exits, even on repeated cancellation
```

`process/extract.py` is synchronous CPU work. It takes only a fetched page and returns immutable `ExtractedContent`. It has no dependency on feeds or `Article`. It calls Trafilatura's `bare_extraction`, which returns plain text without a metadata header. Metadata supplies the title and URL. Small functions in the same folder validate the URL and compute SHA-256. These functions do no network I/O and store nothing.

`build_extractor` creates one callable with a shared semaphore. Its calls run extraction in threads and propagate the calling context. Wiring combines the extracted content with the original feed item after the thread returns. A cancelled call keeps its slot until the running thread exits. A new callable has its own limit. Replaying saved pages through a new callable gives the same article values and keys. No pipeline, storage or retry policy is added here.

## Stages and contracts

| Stage | Planned interface |
| --- | --- |
| Discovery, built in step 1 | `Source.parse` turns response bytes into `FeedItem` values. `RssSource` handles RSS and Atom. News sitemaps are the expected second implementation. |
| Fetch, built in step 2 PR 1 | `Fetcher.fetch` returns a `FetchedPage` or raises `FetchError`. HTTPX and Protego implement the fetching policy. |
| Process, built in step 2 PR 2 | Plain functions produce immutable ExtractedContent from a fetched page. Wiring runs them in bounded threads and adds discovery context to build the Article. |
| Embed | Embedder protocol shared by both paths turns a batch of texts into local vectors tied to a model and dimension. |
| Store | Concrete Postgres queues (fetch and index) and article store. The article store is the source of truth for rebuilding the index. |
| Index | Index protocol writes the searchable representation and returns separate ordered lexical and vector lists. |
| Query and rank | Plain functions parse queries and fuse by rank. No reranker: relevance is not a target. One can be added in `rank/` later without touching the index or ingestion. |
| Pipelines and wiring | Pipelines order the stages and open their spans. Per-path wiring selects implementations from configuration. |

## Storage and pipeline, built in step 3 PR 1

Green marks the new tables and queue flow. Procrastinate owns its jobs, events, locks and worker tables. A discovery's article ID is null until storage completes it.

```mermaid
erDiagram
    feeds {
        text url PK
        text etag
        text last_modified
    }
    discoveries {
        text url PK
        text feed_url
        timestamptz first_seen_at
        bigint article_id FK
    }
    articles {
        bigint id PK
        text canonical_url UK
        text title
        text text
        text content_hash
        text feed_url
        timestamptz first_seen_at
    }
    procrastinate_jobs {
        bigint id PK
        text queue_name
        text task_name
        jsonb args
        timestamptz scheduled_at
        text status
    }
    articles o|--o{ discoveries : completes
    style feeds fill:#E1F5EE,stroke:#0F6E56
    style discoveries fill:#E1F5EE,stroke:#0F6E56
    style articles fill:#E1F5EE,stroke:#0F6E56
    style procrastinate_jobs fill:#E1F5EE,stroke:#0F6E56
```

```mermaid
sequenceDiagram
    participant P as Procrastinate worker
    box rgb(225,245,238) New in step 3 PR 1
        participant F as Feed polling
        participant S as Postgres storage
        participant IQ as Index queue
    end
    participant H as Shared HTTP fetcher
    Note over P,S: Procrastinate and storage share one Psycopg connection pool
    P->>F: Run durable poll job
    F->>H: Conditional GET, with shared robots and site limits
    H-->>F: Feed bytes, or 304
    alt 304
        F->>S: Update returned validators, retain absent ones
    else feed body
        F->>S: Commit discoveries, fetch jobs and validators together
    end
    F->>P: Schedule next cycle after success
    rect rgb(225,245,238)
        P->>S: Read discovery completion before fetching, added in PR 2
    end
    alt already complete
        S-->>P: Skip download and extraction
    else incomplete
        P->>H: Fetch discovered article
        P->>P: Extract in bounded thread
        P->>S: Lock discovery, compare canonical URL and hash
        alt discovery completed concurrently
            S-->>P: Duplicate, leave article unchanged
        else new or changed article
            S->>IQ: Save expected hash and traceparent
            S->>S: Commit article, index job and completed discovery together
        else equal hash
            S->>S: Preserve earliest time, mark discovery completed, no index job
        end
    end
    P->>P: Acknowledge fetch job after commit or completed delivery
    Note over IQ: Step 4 consumes each job through a plain Procrastinate task
```

Procrastinate opens one Psycopg connection pool for the worker lifetime. `Store` borrows from that same pool for each transaction. It returns connections after commit or rollback. The queue insertion still uses the connection borrowed by storage, so the article and its indexing job commit together.

One fetcher and extraction callable live for the worker lifetime. Poll and fetch jobs share a hostname execution lock in mutex mode. Only one job per original hostname runs. Other jobs for that hostname stay queued without occupying job slots. Several paused original hosts can still fill all slots. Redirects can also bring jobs with different hostname locks to one paused destination. Waiting there holds a job slot but no HTTP request permit. The limits and their scope are listed in [Worker concurrency](operations.md#worker-concurrency). A future poll does not block ready article jobs. The HTTP limits remain upper bounds, including on redirects. A feed URL has its own queueing lock, so only one future poll waits. Removing a feed stops its chain on the next delivery. A successful poll or a terminal failure schedules the next cycle. Temporary failures reuse the same job with a future retry time. Startup and periodic recovery handle interrupted jobs, as described below.

A completed discovery points to its article. The handler reads that marker before fetching and returns successfully if it is complete. This adds one primary-key lookup per fetch job. The connection is returned before any HTTP request. Storage still checks the marker under its row lock, since two deliveries could both read an incomplete discovery. It prevents an old fetch job from overwriting content that another URL has since updated. Conflicting discoveries retain the earliest observation, even if a later observation commits first. Storage uses that persisted time instead of the job's earlier snapshot and corrects an already stored article when needed. An equal content hash keeps the current text and title. Different URLs may resolve to the same canonical URL; the article keeps their earliest discovery time. Index jobs contain the article ID and expected hash. The future consumer must check that hash before committing writes. The payload carries `traceparent`, currently null for polling; instrumentation arrives in PR 3.


## Retries and recovery, built in step 3 PR 2

Green marks the retry policy and recovery wiring. Procrastinate owns claims, attempt counters, event history and job state changes.

```mermaid
sequenceDiagram
    participant W as Procrastinate worker
    participant P as Poll or article task
    box rgb(225,245,238) New in step 3 PR 2
        participant R as Retry policy
        participant M as Recovery task
    end
    participant DB as Postgres jobs
    W->>P: Run registered handler
    alt success
        P-->>W: Return after storage commit
        W->>DB: Mark succeeded
    else failure or shutdown cancellation
        W->>R: Exception and native attempt counter
        alt transient failure and attempts remain
            R-->>W: Future retry time with jitter and site pause
            W->>DB: Requeue the same job and retain its payload
        else permanent failure or exhausted
            R-->>W: No retry
            W->>DB: Retain failed job and events
        end
    end
    Note over W,DB: A poll schedules its next cycle after success or any terminal failure
    opt startup or minute tick
        M->>DB: Find doing jobs with missing or stale worker heartbeats
        M->>DB: Retry through Procrastinate, or fail exhausted jobs
        Note over M,DB: Native retry keeps an existing queued successor when locks conflict
    end
```

A pending successor has the same queueing lock as its poll. Scheduling that successor before a temporary failure would conflict with retrying the current job. Polling lets Procrastinate schedule temporary retries. It schedules the next cycle after success or any terminal failure. A permanent failure ends its job on the first attempt but keeps the feed's regular polling chain. The `schedule_next_poll` helper computes the remaining interval once. A crash before scheduling is handled by stalled-job recovery.

The recovery task runs at startup and once a minute. Its native priority puts it ahead of ordinary jobs at the next free worker slot. It considers worker heartbeats, so a long task with a live worker is left alone. Heartbeats update every ten seconds or one third of the configured stale threshold, whichever is shorter. Worker pruning uses that same threshold. If a stalled poll already has a queued successor, Procrastinate 3.12 marks the old job failed and keeps the successor. This releases its execution lock without project code cancelling or replacing jobs.

The retry policy uses the library's extension point for a capped doubling delay with jitter. It retries HTTP 408, 429 and 5xx responses, timeouts and connection failures. Robots denials, other HTTP errors, unsupported content, oversized responses and empty extraction end their jobs at once. Transient database failures can retry too. The classifier reads typed errors, HTTP status codes and the original causes preserved by HTTPX and Procrastinate wrappers. It does not match error text. Unknown errors fail without an automatic retry.

The shared `is_last_attempt` helper includes the current execution in the configured total. The backoff window doubles from its base up to its cap. Jitter chooses a point in the second half of that window. A 429 or 503 retry waits at least as long as the fetcher's remaining capped site pause. Queued retries reserve no worker slot. A small worker middleware turns task cancellation into a distinct retryable interruption. This keeps exhausted cancellations in the native failed-job store; native aborted jobs cannot be retried by the administration shell. Failed jobs and their original payloads remain in Procrastinate; error tracebacks use its logs. No error table or second dead-letter store is added.

## Local deployment and telemetry, built in step 3 PR 3

Green marks the Compose deployment and telemetry added by this PR. One application image supplies migrations, the worker and the doctor. Search is not implemented yet.

```mermaid
flowchart LR
    subgraph compose[Local Compose project]
        P[(Postgres and durable jobs)]
        M[Migration command]
        W[Ingestion worker]
        subgraph lgtm[LGTM container]
            C[OTLP collector]
            B[Metrics, traces and logs]
            G[Grafana dashboard]
        end
        P -->|healthy| M -->|schema ready| W
        W -->|articles and jobs| P
        W -.->|batched OTLP/HTTP| C --> B --> G
    end
    W -->|polite requests| F[Publisher feeds and pages]
    classDef added fill:#E1F5EE,stroke:#0F6E56
    class M,W,C,B,G added
```

Postgres and LGTM use persistent volumes. The worker starts after migrations, without waiting for LGTM. Exporters use bounded background queues and timeouts. Export failures can lose telemetry but cannot undo committed articles or jobs. Container memory and worker CPU caps are settings; the replay samples anonymous process memory rather than reclaimable file cache.

```mermaid
sequenceDiagram
    participant P as Poll consumer
    participant Q as Postgres jobs
    participant A as Article consumer
    participant I as Pending index queue
    participant C as Local OTLP collector
    rect rgb(225,245,238)
        Note over P: New trace with job ID and attempt, linked to queued context
        P->>P: fetch_feed, parse_feed, discover spans
        P->>Q: Fetch job with discovery span's traceparent
        Q->>A: Original URL, first-seen time and traceparent
        Note over A: New trace with job ID and attempt, linked to discovery
        A->>A: Completion check, then fetch, extract and store spans
        A->>I: Index job with storage span's traceparent, in article transaction
        A-->>Q: Acknowledge after commit
        P-->>C: Cycle summary, source logs and spans
        A-->>C: Stored, duplicate or failed outcome; retries and dead letters
    end
```

The completion check can end a repeated delivery before another HTTP request. Storage retains its transactional guard. Each job attempt has a new trace linked to its producer span. Later polls and retries have their own traces. Continuing a producer's trace would also work and would not require keeping its span open. The indexing consumer will follow the same link rule in step 4. No stored outcome is reported as indexed. `telemetry.py` owns providers, exporters, JSON logging and propagation. Pipeline code names the stages. Wiring passes the telemetry object and supplies the native worker middleware; stages and storage make no OpenTelemetry calls.

Consumer spans carry the native job ID and its attempt counter plus one. Failure logs carry those fields too. One `job_source` helper reads an article URL or feed URL; maintenance jobs have no source URL. `RetryPolicy.will_retry` supplies the decision used by the queue, telemetry and next-poll scheduling. Span and log batches and metric exports share a configurable 15-second interval. Backend tests use one second. The POC keeps 100% tracing until step 6 measures its cost.


## Word and meaning indexes, built in step 4

Postgres computes a word index from each article's full title and body. A separate native job embeds the title followed by the body, truncated to 256 tokens, as 384 numbers. Green marks the new columns and flow.

```mermaid
erDiagram
    articles {
        bigint id PK
        text canonical_url UK
        text title
        text text
        text content_hash
        timestamptz first_seen_at
        tsvector word_index "NEW: computed by Postgres; GIN index"
        vector embedding "NEW: nullable, 384; cosine HNSW"
        text embedding_model "NEW"
        integer embedding_dimension "NEW"
    }
    procrastinate_jobs {
        bigint id PK
        json args "article_id, expected hash, traceparent"
        text status
    }
    articles ||--o{ procrastinate_jobs : "article and index job commit together"
    style articles fill:#E1F5EE,stroke:#0F6E56
```

```mermaid
sequenceDiagram
    participant Q as Native Procrastinate worker
    box rgb(225,245,238) New in step 4
        participant I as Indexing pipeline
        participant E as Shared local embedder
    end
    participant DB as Postgres articles
    Q->>I: Run one index job with article ID and expected hash
    I->>DB: Read current article, return connection
    alt missing, stale or already embedded
        I-->>Q: Return without inference
    else needs embedding
        I->>E: Embed title and body in a bounded thread
        Note over E: One model; cancellation retains the thread permit
        E-->>I: One 384-number embedding
        I->>DB: UPDATE where ID and hash match and embedding is absent
        DB-->>I: Commit, or no changed row
        I->>I: Report indexed outcome and freshness after a successful commit
        I-->>Q: Return
    end
    Q->>Q: Acknowledge through the normal native path
    Note over Q,DB: A crash after commit can repeat the job safely
```

`Embedder` accepts a sequence of texts and returns vectors in the same order. Each task passes one text today. `Index` writes a vector conditionally and returns word and vector candidates as separate ranked lists of article IDs. The implementations stay behind their contracts. The worker shares its existing connection pool and native retry/recovery policy; it adds no queue-claim loop or custom completion function.

The content hash covers the title and full body. A changed hash clears the old embedding while saving the article and index job together. Model name and dimension live with each embedding; startup rejects incompatible data. With the worker stopped, rebuilding clears only embeddings and metadata and queues each stored article again. Word search and first-seen times remain available.

The embedder validates model output once. The pipeline and index trust the shared `Vector` type. Each pooled database connection registers pgvector when it opens, before any indexing or search call. Robots parsing, article extraction and embedding use the same thread helper. It keeps the concurrency permit until the thread exits, including after repeated cancellation.
