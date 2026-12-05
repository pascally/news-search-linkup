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
        EmbedArticle[Embed in batches]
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
    participant IX as Postgres index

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
    I->>IQ: claim a batch of index jobs
    I->>I: embed the batch locally
    I->>IX: write lexical and vector entries and mark the jobs done, in one transaction
    I->>I: record feed-to-searchable delay
```

## One search request (planned)

```mermaid
sequenceDiagram
    participant C as API client
    participant API as Search API
    participant DB as Postgres index

    C->>API: GET /search?q=...
    API->>API: parse query, embed it locally
    API->>DB: lexical top N and vector top N
    DB-->>API: two ranked lists
    API->>API: fuse by rank
    API->>DB: load fields for the final results
    API-->>C: ranked articles
    Note over API: records search duration, one span per stage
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

## Stages and contracts

| Stage | Planned interface |
| --- | --- |
| Discovery, built in step 1 | `Source.parse` turns response bytes into `FeedItem` values. `RssSource` handles RSS and Atom. News sitemaps are the expected second implementation. |
| Fetch | Fetcher protocol returns page content for extraction. |
| Process | Plain functions extract the article, canonicalize its URL, and compute its deduplication key. |
| Embed | Embedder protocol shared by both paths turns a batch of texts into local vectors tied to a model and dimension. |
| Store | Concrete Postgres queues (fetch and index) and article store. The article store is the source of truth for rebuilding the index. |
| Index | Index protocol writes the searchable representation and returns separate ordered lexical and vector lists. |
| Query and rank | Plain functions parse queries and fuse by rank. No reranker: relevance is not a target. One can be added in `rank/` later without touching the index or ingestion. |
| Pipelines and wiring | Pipelines order the stages and open their spans. Per-path wiring selects implementations from configuration. |
