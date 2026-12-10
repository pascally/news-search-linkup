# Architecture

The worker discovers articles, fetches and extracts their text, and indexes them. The API reads the index through its own Postgres pool. Both processes run from the same image. [Components](components.md) · [Operations](operations.md)

## Data flow

```mermaid
flowchart LR
    Publishers["RSS feeds and article pages"]
    Worker["Ingestion worker"]
    API["Search API"]
    Client["Search client"]
    PG[("Postgres: articles, jobs and indexes")]
    Grafana["Local Grafana"]
    Worker --> Publishers
    Worker --> PG
    Client --> API --> PG
    Worker -.-> Grafana
    API -.-> Grafana
```

Discovery, fetch, extraction, embedding, retrieval and ranking each live in their own module. Wiring picks the implementations. Feed parser, fetcher, embedder and index have contracts. The worker shares a database pool with Procrastinate, article storage and indexing.

`FeedParser.parse` returns `FeedItem` values with a `discovered_url`. `Fetcher` handles both `fetch_page` and conditional `fetch_feed` calls. `FetchedPage.final_url` and `FetchResponse.final_url` name the URL reached after redirects.

```mermaid
classDiagram
    class FeedParser {
        parse(content, feed_url, first_seen_at) FeedItem[]
    }
    class RssFeedParser
    class Fetcher {
        fetch_page(url) FetchedPage
        fetch_feed(url, etag, last_modified) FetchResponse
    }
    class HttpFetcher
    class FeedItem {
        discovered_url
    }
    class FetchedPage {
        final_url
        content
    }
    class FetchResponse {
        final_url
        content
        status
        etag
        last_modified
    }
    FeedParser <|.. RssFeedParser
    Fetcher <|.. HttpFetcher
    FeedParser --> FeedItem
    Fetcher --> FetchedPage
    Fetcher --> FetchResponse
```

## Ingesting one article

```mermaid
sequenceDiagram
    participant P as Publisher
    participant W as Worker
    participant D as Postgres
    W->>P: Run poll_feed and fetch_feed with saved validators
    P-->>W: Feed bytes with a new article link
    W->>D: record_discoveries and enqueue_article_ingestion together
    W->>D: Claim ingest_article and check discovery_is_complete
    W->>P: Check robots and fetch_page
    P-->>W: Article HTML
    W->>W: Extract title, text, canonical URL and hash
    W->>D: Commit the new article, enqueue_article_indexing and discovery completion
    W->>D: Acknowledge ingest_article
    W->>D: Claim index_article and load_article_for_indexing
    W->>W: Embed the title and opening text
    W->>D: write_embedding if the ID and expected hash match
    W->>D: Acknowledge index_article
```

- **Discovery.** Each feed has one waiting poll. A poll uses ETag or Last-Modified when the server provides it. A 304 yields no discoveries. A damaged feed can still contribute its valid links. A warning names the feed and gives the reasons for any skipped entries or parser flags.
- **Fetch.** One feed poll or article ingestion job per hostname can run at a time. HTTP requests, robots requests and redirect hops also share request limits. Wait for spacing or site cooldown before taking a global request slot. Check that the robots decision is still fresh once the request is admitted.
- **Storage.** Save one article per canonical URL. A changed title or body changes the hash and clears the old vector. Save the article and its article indexing job in one transaction. Each job can run again safely after a crash. It checks the current hash before writing.
- **Recovery.** Temporary failures can retry with backoff. Permanent failures go straight to failed jobs. Startup and periodic recovery check for stalled jobs. The next normal poll is queued after a success or a final failure.
- **CPU work.** Extraction returns only what comes from the page. Wiring attaches the feed and discovery time. Robots parsing, extraction and embedding use bounded threads. A cancelled call keeps its permit until its thread exits.

## Search

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant S as Search pipeline
    participant E as Local embedder
    participant D as Postgres
    C->>A: GET search with a query
    alt All four slots busy
        A-->>C: Return 503
    else Slot available
        A->>S: Run search
        S->>E: Embed the parsed query
        S->>D: Read up to 50 word candidates
        S->>D: Read up to 50 vector candidates
        S->>S: Merge by reciprocal rank and keep ten IDs
        S->>D: Load title, URL and first-seen time
        S-->>A: Ordered hits
        A-->>C: Return results and release the slot
    end
```

The CLI calls the same pipeline directly. Plain word queries require all normalized terms. Meaning search uses cosine distance and HNSW. The API loads the pinned model once per process. Search reads use `NEWS_SEARCH_DATABASE_URL`, which defaults to the main database.

## Stored data

```mermaid
erDiagram
    articles {
        bigint id PK
        text canonical_url UK
        text title
        text text
        text content_hash
        timestamptz first_seen_at
        tsvector word_index
        vector embedding
        text embedding_model
        integer embedding_dimension
    }
    procrastinate_jobs {
        bigint id PK
        json args
        text status
    }
    articles ||--o{ procrastinate_jobs : "has indexing jobs by article ID in payload"
```

Feeds keep validators and discoveries keep the original URL and first-seen time. Postgres computes the word index from the full title and body. A separate job embeds up to 256 tokens as a vector of 384 numbers. Startup checks the stored model and dimension. `prepare_embedding_rebuild` clears embeddings and queues jobs for stored articles. `Index.write_embedding` saves vectors. `Index.search_words` and `Index.search_vectors` return ranked article IDs.

## Telemetry

The worker and API send traces, logs and metrics to the local collector over OTLP. Each job attempt starts a trace and links to the producer span when the job carries one. Its span has the job ID and attempt. JSON logs include the trace ID. The dashboard shows feed-to-searchable time, article outcomes, retries and failed jobs. API spans show where a search spent its time.

## Benchmark run

```mermaid
flowchart LR
    Corpus["Saved articles served as local RSS and HTML"] --> Replay["Run the 100k replay and kill the worker halfway"]
    Replay --> Recover["Restart and verify stored URLs and vectors"]
    Recover --> Fresh["Measure freshness with five-minute polls"]
    Fresh --> Cold["Restart Postgres and start a fresh API"]
    Cold --> Ramp["Run the k6 ramp with indexing active"]
    Ramp --> Report["Save results and remove the test stack"]
```

The official benchmark starts a disposable Compose project. After the bulk replay, the feed releases new articles at about 1.2 a second. Freshness uses the normal five-minute poll. The cold ramp reuses that index and polls every five seconds so each hold overlaps vector writes. [Runbook](operations.md#run-the-benchmark)
