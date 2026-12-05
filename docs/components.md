# Components

Each stage sits behind a module or a contract, so a component can be replaced without touching the others. Choices are made by comparing one or two options, not by prototypes. The last column is the scaling path: what breaks first, and what replaces it. Thresholds are rough orders of magnitude, not measurements.

| Stage | Choice | Main alternative | Why this one | Switch when |
|---|---|---|---|---|
| Discovery | RSS and Atom feeds through `feedparser` 6.0.14 | A standard-library XML parser | Handles both formats and recovers entries from damaged feeds. We keep valid links and combine parser and skip reasons into one warning per parse. | Feeds miss sections: add news sitemaps (below) |
| Fetch | `httpx`, async, with a limit per site | Scrapy | Small, enough for about 100 sites | Thousands of sites, or fetching across several machines |
| Extraction | `trafilatura` | Per-site parsers | Good general accuracy, no setup | A key site extracts badly |
| Queue and storage | Postgres, through a queue library (roadmap step 3 compares it with hand-written `SKIP LOCKED`) | A message broker (RabbitMQ, Kafka, SQS) | One service for data and queue, with transactions | Around 1,000 jobs a second, or several consumers reading the same events |
| Index | Postgres full-text + pgvector | OpenSearch | No extra service; hybrid search in one database | Several million articles, or a need for BM25, analyzers or sharding |
| Embeddings | `all-MiniLM-L6-v2` through ONNX Runtime, local | `bge-small-en-v1.5` | Same size (384 dimensions), smaller model (6 layers against 12), so faster; to be measured at roadmap step 4 | The known-item check fails, or multilingual search (requires re-embedding) |
| Ranking | Rank fusion only | A small cross-encoder reranking the top results | No second model run on each search, no training data; relevance is not a target | Relevance becomes a goal: add a reranker in `rank/`, then learning to rank once click data exists |
| API | FastAPI | — | Stateless: scales by adding instances | Search load passes what one machine holds: a few hundred searches a second |
| Observability | OpenTelemetry + local Grafana (all-in-one image) | Grafana Cloud | Runs locally, no account | The project is deployed |

Postgres plays three roles here: article store, queue and index. Each role is behind its own module or contract, so each can move to a dedicated service on its own.

Postgres full-text ranking is not BM25. If ranking quality becomes a goal, the index contract allows OpenSearch, or a BM25 extension for Postgres, without changing the other stages.

## What is built now so scaling stays open

| Seam, built now | Lets you later | Cost now |
|---|---|---|
| Indexing is its own step, fed by its own queue | Add index workers, rebuild the index, or run a second engine beside Postgres while migrating | One more job type |
| The embedder takes a batch of texts | Move embedding to batched or GPU serving | None: batching is also faster on CPU |
| Search reads through its own database URL | Point search at a read replica | One setting |

Everything else in the "Switch when" column is written down, not built.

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

## Search load: what one machine holds

Each search embeds the query with a small local model and runs two Postgres queries, so CPU and Postgres set the limit. With 12 cores shared with Postgres, the API and ingestion, expect a few hundred searches a second. This is an estimate until the final load test measures it.

Beyond that, in order of cost:

1. **Cache repeated queries** for a few seconds: news queries cluster on the same topics. Measure without the cache first, so the cache does not hide the real cost.
2. **Fetch fewer candidates** from each index under load.
3. **Add API instances** behind a load balancer: the API is stateless, so this is configuration, not code.
4. **Move model inference** to batched or GPU serving when CPU cost per search dominates.

Thousands of searches a second is a several-machine setup, not a target for this laptop. When the load exceeds capacity, the API must refuse quickly (HTTP 503) instead of queueing requests until every response is slow.
