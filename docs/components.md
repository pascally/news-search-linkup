# Components

The worker and API run from the same image. One Postgres service holds articles, jobs and both search indexes. The [decision log](decisions.tsv) records the alternatives we tried or ruled out.

| Stage | Choice | Main alternative | Why this one | Switch when |
|---|---|---|---|---|
| Discovery | RSS and Atom through feedparser | A hand-written XML parser | Feedparser reads both formats and recovers valid entries from damaged feeds. | Feeds miss important sections. Try news sitemaps before a crawler. |
| Fetch | HTTPX and Protego | Scrapy | A small async fetcher enforces the site's robots rules, delay and cooldown. Scrapy would still need project code for those policies. | Feeds and sitemaps leave coverage gaps that require following links across multiple sites. |
| Extraction | Trafilatura | Per-site parsers | One pass extracts the title, canonical URL and text, with reader comments excluded. | An important publisher consistently extracts badly. |
| Queue and storage | Postgres, Procrastinate, Psycopg and Alembic | RabbitMQ or Kafka | Saving an article and queuing its index job share one transaction. | Switch when several independent consumers need the same events, or throughput nears what one Postgres queue can sustain. Use 1,000 jobs/s as a rough point to test capacity. Our replay processed about 60 articles/s, or about 113 article ingestion and indexing jobs/s. [Replay data](benchmarks/006-index-priority.json) |
| Workflow | Chained Procrastinate jobs | Temporal | Each short step has its own job and retry. | Article processing grows into a long workflow with many steps or waits of hours or days, and chained jobs become hard to follow and recover. |
| Model | MiniLM through FastEmbed and ONNX Runtime | PyTorch or direct ONNX Runtime | A local model keeps query embedding off the network. FastEmbed handles tokenization, loading and normalization. | Use PyTorch if a required model has no usable ONNX export. Use ONNX Runtime directly if a required model needs preprocessing FastEmbed does not support. |
| Index | Postgres full-text search and pgvector HNSW | OpenSearch | Postgres keeps the word index current. Native index jobs write vectors only for the current hash. Both reads stay in one database. | Postgres reads keep p95 above 200 ms at 20 searches/s after tuning, or search needs an analyzer Postgres cannot provide. |
| Ranking | Reciprocal rank fusion | A cross-encoder reranker | Combining two ordered lists takes no second model call. | Ranking quality becomes a target with its own evaluation. |
| API | FastAPI and Uvicorn | A hand-written HTTP server | The API and CLI reuse the search pipeline. The API has one counter for admission. | Successful latency or 503s miss the search target at the expected load. |
| Telemetry | OpenTelemetry and local Grafana | Hosted telemetry or separate local services | The SDK batches signals and Grafana shows linked job traces locally. | Export loss, CPU, memory or storage use exceeds the budget. |
| Benchmark | Pinned Newswire sample, SQLite and k6 | Live publishers or a hand-written load driver | Saved articles replay offline. k6 sends requests on schedule and counts missed sends. | The target workload needs a more representative corpus or a different traffic pattern. |

## Where to scale first

Step 6 reached 60 searches/s without a rejection, about **3× the target**. The repeat on the shared host reached 30/s without a rejection, or **1.5× the target**. Both passed at 20/s. The replay reached 56.4 articles/s against roughly 1.2 articles/s needed, about **47× the target**. The replay used six CPUs and short historical articles. These rates are capacity measurements on the tested setups. [Benchmarks](benchmarks.md)

1. **Add API processes first when search demand approaches the observed limit.** Search is stateless. Each process needs its own model, connection pool and admission counter. Check latency, memory and 503s as processes are added.
2. **Move search reads to a replica when Postgres is the limit.** Use the database spans and resource measurements to confirm that limit. The API already accepts a separate read URL. Check replication delay against freshness before using it.
3. **Add indexing capacity when the queue grows and freshness slips.** The index queue can have its own workers. The embedder accepts a batch of texts if batch serving later saves work. If we also add fetch workers, they must honor one set of request limits per site. Route each site to one fetch worker or share the limit state.

## Known limits

- The four-slot API returned fast 503s at 80 searches/s in the original ramp and 40/s in the repeat. Consider a short, bounded queue if brief bursts cause rejections while there is spare time under 200 ms. Consider per-client limits if one caller uses most of the slots. The static comparison spent about 24 ms at p95 on the vector read and 8 ms on query embedding. Overlapping word search with embedding would leave the larger read in place. [Search measurements](benchmarks.md#search-sanity-check-at-100000-articles)
- MiniLM embeds the title and opening text that fit in 256 tokens. Meaning search can miss later details. A longer input model or vectors for individual passages would cover more text. The word index covers the full article.
- The POC stores one current row per canonical URL and does not schedule article recrawls. Feed update signals and conditional HTTP requests are possible starting points if same-URL edits matter.
- Grafana stayed under its memory cap during the replay. We keep all traces so links remain useful. Revisit sampling if longer retention or higher volume puts telemetry under pressure. [Telemetry measurement](benchmarks.md#ingestion-freshness-and-recovery)
