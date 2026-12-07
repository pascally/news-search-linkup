# Benchmarks

The scale checks use the real local services. See the [runbook](operations.md#run-the-benchmark) for setup and the [decision log](decisions.tsv) for changes made during earlier runs.

## Step 6: replay corpus

**Why a replayed corpus.** The targets are set at 100,000 indexed articles. Real feeds would take months to supply that many, and fetching them at replay speed would burden publishers. The frozen corpus contains 99,964 openly licensed Newswire articles from 1878 to 1930 and 36 saved eval articles. Eight local fake sites each serve their own RSS feed and article pages. The real worker ingests those pages, the database stores them, and the API searches them. This measures the pipeline's capacity under local conditions.

**Limits of the replay.** The Newswire articles date from 1878 to 1930 and have a median of 133 words. We take the first qualifying articles in each year's cached slice, require at least 50 words, and serve them as plain pages. Short, plain pages can make ingestion faster than on modern news. Word search can be faster when a query matches fewer articles. The modern eval articles stand out among the historical ones, which makes the known-item check easier. The crash check detects lost and duplicated articles. Recovery time and freshness depend on the workload.

## Ingestion, freshness and recovery

The 100,000-article replay on an arm64 Mac with 12 Docker cores took 29 min 34 s, or 56.4 articles per second. It included the initial feed polls, queue analysis and recovery. The worker had six CPUs and six concurrent embeddings, with a 512 MiB memory cap. After a SIGKILL with 50,172 articles searchable, the queue drained in 12 min 43 s. All expected URLs, current vectors and completed jobs were present, with zero duplicates or failed jobs. [Replay data](benchmarks/006-index-priority.json)

The regular one-CPU worker polled a paced feed every five minutes. All 70 articles in the first-minute cohort became searchable within ten minutes. The median was 4 min 37 s and the slowest took 5 min 3 s.

The replay's collector accepted 709,047 spans with zero refused spans or failed exports. Tempo grew by about 331 MiB. Grafana used 3,158 CPU-seconds and peaked at 670 MiB of sampled anonymous memory under its 1 GiB cap. Worker memory peaked at 397 MiB under 512 MiB. These are whole-container measurements. The POC keeps every trace so job links remain useful.

The latest full retry reached the halfway kill at 50,106 searchable articles. After restart, a job claim exceeded Postgres's 10-second statement timeout and the worker exited. The run stopped before it could verify recovery, freshness or search. Both `main` and the cleanup branch recovered all 16 articles and vectors in a small restart check. The timeout occurred under full replay load. There is no query plan from the failed claim. [Retry report](benchmarks/007-retry-stopped.json) · [Small restart checks](benchmarks/007-small-restart.json)

## Search sanity check at 100,000 articles

Word search required all normalized query words in this comparison. Each mode used the same saved articles and 20 known-item queries. The exact copy had the HNSW index removed. The check verified the vector query plans.

| Vector mode | Eval hits | Embed p95 | Words p95 | Vectors p95 | Fuse p95 | Load p95 | Search p95 | 503s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| HNSW 50 | 9/20 | 7.50 ms | 9.53 ms | 9.39 ms | 0.26 ms | 6.78 ms | 26.70 ms | 0/1,203 |
| HNSW 200 | 15/20 | 7.59 ms | 9.78 ms | 12.81 ms | 0.29 ms | 7.11 ms | 31.37 ms | 5/1,201 |
| HNSW 400 | 15/20 | 7.47 ms | 11.07 ms | 16.84 ms | 0.27 ms | 6.71 ms | 33.80 ms | 40/1,203 |
| HNSW 800 | 17/20 | 7.39 ms | 10.44 ms | 23.58 ms | 0.33 ms | 7.63 ms | 42.69 ms | 77/1,202 |
| Exact | 18/20 | 6.31 ms | 17.25 ms | 209.25 ms | 0.27 ms | 14.95 ms | 233.35 ms | 115/1,202 |

These are medians of three hold p95s at 20 searches/s on a shared host without ingestion. k6 dropped zero sends and saw no errors besides 503s. Search p95 ranged from 33.49 to 405.66 ms at 800 and 214.46 to 390.97 ms with exact search. Use the cold ramp below to assess the live latency target. The comparison reproduces the earlier hit counts. Of the settings tried, 800 is the smallest within one hit of exact search. [Current comparison](benchmarks/007-search-modes.json) · [Earlier selection evidence](benchmarks/006-search-ef-followup.json)

To reproduce the table, prepare the local model with `make setup`. Use two disposable copies of the same 100,000-vector index. Drop only the `articles_vectors` index on the exact-search copy. Point each URL to the database's loopback port and run:

```sh
NEWS_SEARCH_DATABASE_URL=postgresql://news:news@127.0.0.1:55432/news_hnsw \
NEWS_EXACT_SEARCH_DATABASE_URL=postgresql://news:news@127.0.0.1:55432/news_exact \
uv run --offline --no-sync python -m scripts.bench_search_modes
```

The script uses the search pool and the same k6 timing as `news bench`. It runs a loopback API and records stage spans in memory. Compare settings within the same run because machine and transport affect latency. The current 100k baseline for `news eval` is 17 of 20.

## Cold search ramp with HNSW 800

At 100,000 articles the HNSW index took 195 MiB. Postgres has 384 MiB of shared buffers within its 1.5 GiB cap. Restarting Postgres starts with empty shared buffers. The operating system's file cache can still hold pages.

The cold ramp started the API without a search warmup. A one-CPU worker polled every five seconds while the local feed published at 100,000 articles a day. Each hold overlapped indexing. k6 v1.3.0 ran one 20-second hold at each rate on the 12-core Docker host. [Ramp data](benchmarks/006-search-cold-ramp.json)

| Searches/s | Server p50 | Server p95 | 503s | Newly searchable |
|---:|---:|---:|---:|---:|
| 10 | 19.0 ms | 49.9 ms | 0/201 | 21 |
| 20 | 18.2 ms | 35.5 ms | 0/400 | 26 |
| 30 | 19.7 ms | 46.4 ms | 0/601 | 22 |
| 40 | 18.0 ms | 30.9 ms | 0/800 | 26 |
| 60 | 18.1 ms | 32.3 ms | 0/1,201 | 21 |
| 80 | 18.4 ms | 38.1 ms | 3/1,601 | 23 |

At 80 searches/s, three requests found all four slots busy and got fast 503s. Their client p95 was 23.8 ms. k6 dropped zero sends and saw no other errors. The runner now runs the same ramp after the normal freshness check and records the exact number of vectors before starting search.

### Repeat on the saved index

After the full retry stopped, the runner's freshness and search phases used a disposable copy of the saved 100,000-vector index. The default development stack was running on the same host. All 70 timed articles became searchable within ten minutes. The median was 4 min 38 s and the slowest took 5 min 4 s. The cold ramp started with **100,099 vectors** after restarting Postgres. The first two holds also drained queued work from the five-minute freshness polls. Later holds kept pace with the timed arrivals. [Repeat data](benchmarks/007-steady-verification.json)

| Searches/s | Server p50 | Server p95 | 503s | Newly searchable |
|---:|---:|---:|---:|---:|
| 10 | 18.9 ms | 47.0 ms | 0/200 | 162 |
| 20 | 19.1 ms | 42.8 ms | 0/401 | 150 |
| 30 | 18.1 ms | 33.1 ms | 0/601 | 25 |
| 40 | 18.5 ms | 41.1 ms | 4/801 | 21 |

The repeat passed at 20/s. The first 503s came at 40/s. Their client p95 was 50.2 ms. k6 dropped zero sends and saw no other errors. The known-item check found 17 of 20 articles. The earlier and repeat ramps each ran once. Their first rejections came at different rates on the shared machine.

The earlier comparison of caps 1, 2 and 4 saw zero new vectors in its search windows. The cold ramp verifies indexing during each window and uses the deployed cap of four. [Earlier cap data](benchmarks/006-index-priority.json)

## Step 4: embedding capacity gate

`uv run --offline --no-sync python -m scripts.bench_embeddings` measures inference on the saved pages. Three trials at the one-CPU default reached 14.17 to 17.06 articles/s, with median 14.88 and about 267 MiB of sampled anonymous memory. Three trials at three CPUs and three concurrent calls reached 43.00 to 43.40 articles/s, with median 43.16. Both used one inference thread per call and checked every output. CPU was the limiter at the default. These rates are for embedding alone. [One CPU](benchmarks/004-one-cpu.json) · [Three-CPU comparison](benchmarks/004-embeddings.json)

## Saved-input checks

`make check-stack` exercises normal operation, SIGKILL and SIGTERM on 16 articles. The default one-CPU profile passed all nine cases and sampled a peak of about 367 MiB for the worker. The stack checks preserve articles, job payloads and an existing trace across service restarts. These small runs check behavior and resource use. [Stack data](benchmarks/004-one-cpu-stack.json) · [Fixture setup](operations.md#offline-stack-verification)
