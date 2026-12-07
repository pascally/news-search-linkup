# Benchmarks

One section per measurement, written when a question needs a number. Each records the question, the command and committed script that ran it, the machine and versions, the number of runs and their spread, the limiting resource, and what the result does not cover.

## Step 6: replay corpus

**Why a replayed corpus.** The targets are set at 100,000 indexed articles. Real feeds would take months to supply that many, and fetching them at replay speed would burden publishers. The frozen corpus contains 99,964 openly licensed Newswire articles from 1878 to 1930 and 36 saved eval articles. Eight local fake sites each serve their own RSS feed and article pages. The real worker ingests those pages, the database stores them, and the API searches them. This measures the pipeline's capacity under local conditions.

**Limits of the replay.** The Newswire articles date from 1878 to 1930 and have a median of 133 words. We take the first qualifying articles in each year's cached slice, require at least 50 words, and serve them as plain pages. Short, plain pages can make ingestion faster than on modern news. Word search can be faster when a query matches fewer articles. The modern eval articles stand out among the historical ones, which makes the known-item check easier. The crash check detects lost and duplicated articles. Recovery time and freshness depend on the workload. The cap comparison uses the same workload for caps of 1, 2 and 4.

### Full replay stopped before the rate check

On December 7, 2026, two attempts replayed the same frozen bundle on the arm64 Mac with 12 Docker cores. Both started with an empty database. The worker had six CPUs, six concurrent embeddings, a 512 MiB memory cap and a 1 ms minimum delay per site. The API load driver was k6 v1.3.0. The estimate was 58 minutes per run, including setup and cleanup. To reproduce, follow the [benchmark runbook](operations.md#run-the-benchmark).

| Attempt | Total time | Articles stored at last sample | Searchable | Queued jobs | Peak worker process memory |
|---|---:|---:|---:|---:|---:|
| [First](benchmarks/006-initial.json) | 97 s | 1 | 0 | 100,000 | 329 MiB |
| [With failure logs](benchmarks/006-retry.json) | 88 s | 0 | 0 | 100,000 | 325 MiB |

Both workers exited with code 1 before the two-minute rate check. Docker reported no out-of-memory kill. The retry logs show a database error while Procrastinate was claiming a job in `procrastinate_fetch_job_v2`. The retained log starts inside the traceback. The last progress samples were about 41 seconds after worker launch.

A separate probe queued 100,000 fetch jobs with eight site locks in disposable PostgreSQL 18.7. The direct claim timed out at 10 seconds. One Procrastinate 3.12.0 worker also hit SQLSTATE `57014`, PostgreSQL's statement timeout, while claiming a job. The table had no planner statistics. After `ANALYZE`, the priority index was used and claims took 3 to 21 ms on an idle site and 28 to 29 ms with one site busy across the two probes. The migration lowers the queue's automatic analyze threshold. Rebuilds and benchmark discovery refresh the statistics explicitly after queueing.

The replay stopped before halfway, so crash recovery and full-pipeline throughput remain unmeasured. Freshness, full-index eval, search latency, the 20 requests per second cap comparison and the search breaking point also remain unmeasured.

The retry reported 35 received spans and zero refused spans or failed exports. Tempo grew from 24 to 220 KiB. Grafana used 70.3 CPU-seconds between those samples. This is the whole Grafana container during the failed replay. Sampled peak anonymous memory across both attempts was 71 MiB for Postgres, 436 MiB for Grafana and 53 MiB for the corpus server. The API did not start.

A separate wiring check used 96 bulk articles and a small reserved feed. All 96 had current vectors and one completed job at each stage. The paced feed added six searchable articles. k6 returned 10 successful searches, matching 10 new observations in the API histogram. This check covers the local feed, database and measurement path on a small index.

### Replay after refreshing queue statistics

The [rerun](benchmarks/006-queue-stats.json) used the same host, corpus and six-CPU worker. Its estimate was 58 minutes. The initial polls queued all 100,000 fetch jobs in 31.4 seconds. Queue analysis took 0.19 seconds. Both count toward the replay clock.

At 120.1 seconds the worker had stored 6,821 articles, about 77 per second since the drain started. It had saved zero vectors and had no failed jobs. Fetch and index jobs shared the same priority in this run. Procrastinate claims the oldest eligible job at that priority. The initial fetch jobs were all queued before the index jobs they produced. The last worker logs show it still claiming those fetch jobs. With zero searchable articles, the runner could not project a finish and stopped. The stack was gone after 141 seconds.

Crash recovery, freshness, full-index eval, search latency and the cap comparison still need a completed replay. The API did not start. Peak sampled anonymous memory was 331 MiB for the worker and 514 MiB for Grafana. The collector accepted 27,169 spans and reported zero refused spans or failed exports. Tempo grew from 24 to 3,708 KiB. Grafana used 178.6 CPU-seconds between those samples.

The 96-article Compose check also passed with the new order. The first worker left exactly 96 fetch jobs ready, Postgres refreshed the queue statistics, and the regular worker saved all 96 vectors.

### Full replay with index jobs ahead of fetch jobs

The [rerun](benchmarks/006-index-priority.json) finished in **35 min 33 s** against a 58-minute estimate. It used the same frozen corpus, 12 Docker cores, six replay worker CPUs, six concurrent embeddings, and k6 v1.3.0. The RSS polls queued all 100,000 fetch jobs in 29.3 s. Queue analysis took 0.19 s. The two-minute check found 5,155 searchable articles and projected 46 min 18 s for the full run.

- **Ingestion and recovery.** The worker made all 100,000 articles searchable in 29 min 34 s, or 56.4 articles per second. That includes the initial polls, queue analysis and recovery. The runner killed the worker with 50,172 articles searchable and one job running. After the kill it took 12 min 43 s to drain the queue. The final check matched every expected URL and found 100,000 current vectors, 100,000 succeeded fetch jobs and 100,000 succeeded index jobs. It found zero duplicates or failed jobs.
- **Freshness.** The normal one-CPU worker polled every five minutes and the feed released articles at the 100,000-a-day rate. All 70 articles in the first-minute cohort became searchable within ten minutes. The median was 4 min 37 s and the slowest was 5 min 3 s.
- **Known articles.** The index held all 20 expected URLs. `news eval` returned 6 of them in the top ten for their queries. The recorded baseline was 20 of 20 at the time.

At 20 searches per second, each cap ran three 20-second holds. The table shows the median of each hold's server percentiles for successful searches. The 503 rate is the share of all requests sent. k6 dropped zero sends and recorded zero other errors.

| Concurrent searches | Server p50 | Server p95 (range across holds) | 503 rate |
|---:|---:|---:|---:|
| 1 | 382 ms | 750 ms (558–867 ms) | 87.4% |
| 2 | 365 ms | 802 ms (764–816 ms) | 74.2% |
| 4 | 380 ms | 840 ms (802–871 ms) | 51.2% |

Cap four missed the 200 ms p95 target at the first ramp step, 10 requests per second. It had an 838 ms p95 and returned 503 for 26 of 201 requests. The worker and paced feed ran throughout. Every timed search window counted zero newly vectorized rows. A cap comparison that confirms overlap with vector writes remains open.

Peak sampled anonymous memory was 397 MiB for the worker, 239 MiB for the API, 139 MiB for Postgres and 670 MiB for Grafana. The collector accepted 709,047 spans with zero refused spans or failed exports. Tempo grew by about 331 MiB. The Grafana container used 3,158 CPU-seconds between the before and after samples.

### Search sanity check at 100,000 articles

The retained Compose stack rebuilt the same 100,000 articles in 30 min 26 s. Both HNSW settings used the same graph. The exact-search database was a copy of that database with `articles_vectors` removed. The probe checked the query plans before taking timings. Word search used `websearch_to_tsquery` for all three modes. [Raw comparison](benchmarks/006-search-modes.json)

The probe ran the actual FastAPI request handler in the 512 MiB API container. It admitted up to four searches and embedded one query at a time. Each mode ran the 20 eval queries and three 20-second holds at 20 searches per second. The holds used the same queries and rotated mode order. The table gives the median of the three hold p95s in milliseconds.

| Vector mode | Eval hits | Embed | Words | Vectors | Fuse | Load | Search p95 | 503s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| HNSW 50 | 9/20 | 8.60 | 3.90 | 6.17 | 0.30 | 1.51 | 16.18 | 0/1,200 |
| HNSW 200 | 15/20 | 8.50 | 2.75 | 9.89 | 0.28 | 1.99 | 19.91 | 0/1,200 |
| Exact | 18/20 | 9.60 | 11.30 | 246.56 | 0.25 | 6.93 | 263.85 | 297/1,200 |

Across holds, search p95 ranged from 15.77 to 16.58 ms at HNSW 50, 19.17 to 24.55 ms at HNSW 200, and 253.20 to 324.77 ms with exact search. There were zero missed sends and zero other errors. Exact search spent most of its time scoring vectors for the full index.

To repeat the comparison, prepare a disposable 100k index and clone its database. Drop `articles_vectors` on the exact-search copy. Point `NEWS_SEARCH_DATABASE_URL` at the HNSW copy and `NEWS_EXACT_SEARCH_DATABASE_URL` at the exact copy, then run `python -m scripts.bench_search_modes` in the API container.

The real HTTP API then ran HNSW 200 through three k6 holds at 20 searches per second and cap four. A separate copy started with 100,000 vectors. The normal worker processed a five-minute batch from the feed publishing at 100,000 articles a day. The holds observed 150, 161 and 27 new vectors. Successful searches had p95s of 194.2, 184.3 and 160.7 ms. Median hold p50 was 105.3 ms. The API returned 19 busy responses out of 1,202 requests, with zero missed sends or other errors. [HTTP results](benchmarks/006-search-modes-api.json)

A second comparison tried 400 and 800 on the same frozen graph. Both still returned up to 50 vector candidates. It ran three 20-second holds per setting at 20 searches per second without ingestion. The table gives the median of the three hold p95s. [Follow-up results](benchmarks/006-search-ef-followup.json)

| Vector mode | Eval hits | Embed | Words | Vectors | Fuse | Load | Search p95 | 503s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| HNSW 400 | 15/20 | 8.75 | 4.88 | 15.54 | 0.28 | 3.20 | 27.43 | 0/1,200 |
| HNSW 800 | 17/20 | 8.41 | 4.72 | 24.19 | 0.29 | 2.05 | 35.15 | 0/1,200 |

Search p95 ranged from 26.49 to 28.50 ms at 400 and 32.92 to 37.14 ms at 800. Three HTTP holds at 800 overlapped 477 new vectors in total. The successful search traces gave p95s of 39.52, 40.94 and 41.98 ms. All 1,202 HTTP requests succeeded. Both experiments used the original 128 MiB cache.

Use HNSW 800. It is the smallest tested value within one hit of exact search and under 200 ms at 20 searches per second. The 100k eval baseline is 17 of 20. Exact search found 18 of 20 and exceeded the latency target in all three holds. The small fixture test still expects all 20 hits.

### Cold search ramp with HNSW 800

The HNSW index took 195 MiB, which exceeded the original 128 MiB of shared buffers. Compose now gives Postgres 384 MiB of shared buffers, one quarter of its existing 1.5 GiB cap. This leaves room for other pages. The ramp recorded 24,999 index block reads into Postgres's cache and 55.1 million hits. These counts include indexing and can include reads served by the operating system cache. Postgres sampled at most 48 MiB of anonymous memory and 301 MiB of shared memory. The cgroup reported no out-of-memory events. [Postgres shared buffers](https://www.postgresql.org/docs/18/runtime-config-resource.html#GUC-SHARED-BUFFERS)

The arm64 Mac had 12 Docker cores and ran k6 v1.3.0. The ramp used a separate copy of the 100,000-vector index. Postgres restarted with empty shared buffers. The operating system's file cache could still hold pages. The API started without a search warmup and kept its cap of four. The local feed published at 100,000 articles a day. The one-CPU worker polled it every five seconds so each timed hold overlapped indexing. The shorter polling interval was only for this ramp. [Runbook](operations.md#repeat-the-search-ramp-on-a-retained-index) · [Raw ramp](benchmarks/006-search-cold-ramp.json)

| Searches/s | Server p50 | Server p95 | 503s | Newly searchable |
|---:|---:|---:|---:|---:|
| 10 | 19.0 ms | 49.9 ms | 0/201 | 21 |
| 20 | 18.2 ms | 35.5 ms | 0/400 | 26 |
| 30 | 19.7 ms | 46.4 ms | 0/601 | 22 |
| 40 | 18.0 ms | 30.9 ms | 0/800 | 26 |
| 60 | 18.1 ms | 32.3 ms | 0/1,201 | 21 |
| 80 | 18.4 ms | 38.1 ms | 3/1,601 | 23 |

This was one ramp with a 20-second hold at each rate. The API met the 20 searches/s target, and 60/s was the last step with zero 503s. At 80/s all four slots filled on three requests. Those 503s had a 23.8 ms client p95. Successful searches stayed below 200 ms p95 at every step. k6 dropped zero sends and saw no other errors. The earlier HTTP run used HNSW 200, 128 MiB of buffers and a five-minute feed batch, so it measured a different workload and configuration.

## Step 5: search smoke and known articles

The Compose smoke check ran one search for `Europa Clipper` against the 16 indexed saved-response variants. The API returned ten distinct articles. Grafana received all seven search spans and the API instance's 200 ms histogram bucket. The script sampled peak anonymous API memory at 246,689,792 bytes, about 235 MiB, under the 512 MiB cap. Reproduce with `make check-stack` on the fixture stack. The local Docker host exposed 12 cores.

The offline evaluation used 36 saved news excerpts and 20 paraphrases. `news eval` found 20 of 20 expected URLs in its top ten. On the same corpus, the word search returned candidates for all 20 queries after switching to any-word matching. It had returned candidates for none when it required every word. The count uses the same word search method and 50-candidate limit as the API. The integration test seeds and removes a disposable database. See [the corpus notes](../eval/README.md).

After switching to the built-in Postgres ranking, all 20 queries still returned word candidates and `news eval` still found all 20 expected URLs in the top ten.

These are one smoke search and one deterministic relevance check. Step 6 measures latency and throughput under load.

### Replay startup on PR 8

Two CI runs reached the 20-second replay deadline while the first worker was still storing and indexing the saved articles. About 14 to 16 seconds passed between the last migration log and the worker starting its job loop. The image had no compiled Python dependencies. The read-only replay container compiled them again on each worker start. The Docker build now compiles them once with `uv sync --compile-bytecode`. [CI runs](https://github.com/pascally/news-search-linkup/actions/runs/47789769365)

On the 12-core arm64 Docker host, an interleaved comparison ran each image three times at one CPU and 512 MiB. Both images came from the same commit, with bytecode compilation as the only change. Each run used `scripts/replay_ingestion.py --verify-restart --runs 1` in the Compose worker. Every case kept 16 articles, fetch jobs, indexing jobs, and vectors, and replaying the feed left them intact.

| Case | Before, median and range (s) | With compiled bytecode, median and range (s) |
|---|---:|---:|
| Normal | 3.49 (3.42–3.55) | 2.57 (2.53–2.58) |
| SIGKILL | 4.14 (4.01–4.21) | 1.91 (1.91–1.92) |
| SIGTERM | 2.81 (2.77–2.81) | 1.89 (1.88–2.18) |

Drain time includes worker startup. The comparison image was about 85 MiB larger. In one additional stress run per image at 0.18 CPU, the old image timed out after starting the worker at 19.6 seconds. With compiled bytecode, the worker started at 5.5 seconds and finished the replay in 19.8 seconds. The shipping Docker quota is one CPU. The 20-second waits and assertions are unchanged.

## Step 4: embedding capacity gate

The 30 articles/second gate passes with the user-approved replay profile: 3 CPUs and 3 concurrent single-article embeddings. Three trials reached 43.00 to 43.40 articles/second, median 43.16, with about 217 MiB anonymous memory and zero errors. The former 0.5 CPU, single-inference defaults miss the gate. The final driver verification reached 6.90 to 7.35 articles/second, with a median of 7.32. The initial three single-article trials reached 6.29 to 6.49, median 6.38. The simplest library batch call, eight articles at once, also missed it: 4.48 to 5.48 articles/second, median 5.45. No production batching was added.

Run `NEWS_WORKER_CPUS=0.5 uv run --offline --no-sync python -m scripts.bench_embeddings` after `make setup` and `docker compose build worker`. Add `--batch-size 8` for the batch experiment. [Raw results](benchmarks/004-embeddings.json) record every run.

Both sides use the pinned MiniLM model through FastEmbed, one inference thread, the saved NASA and Schneier pages and Compose's 512 MiB memory limit. Each trial embeds 120 articles after warmup. Outputs are materialized and validated, with no inference errors. The initial single-article runs took 18.50, 18.81 and 19.08 seconds. After the benchmark driver was updated to honor the worker settings, three confirmation runs took 16.32, 16.40 and 17.39 seconds. Both used one thread and one concurrent embedding. These separate runs are not evidence of a speedup. Batch runs took 21.90, 26.81 and 22.01 seconds. Model download and image setup each completed within a minute; the measurement stayed within its 15-minute allowance.

The limiter is the CPU quota. `cpu.max` is `50000 100000`, and each trial consumes almost exactly 0.5 CPU-seconds per elapsed second, with sustained quota throttling. Anonymous memory is about 204 MiB for single articles and 307 MiB for batches. This measures embedding in isolation. The stack check below measures the resident model alongside ingestion. The host is arm64 with 12 logical CPUs available to Docker and load averages near 2. Trials ran consecutively by side, so these results establish that neither meets the gate, rather than a precise batch speed comparison.

The user approved the 3 CPU/3 inference measurement after the smaller profile missed. Reproduce it with `NEWS_WORKER_CPUS=3 NEWS_EMBED_CONCURRENCY=3 uv run --offline --no-sync python -m scripts.bench_embeddings`. Each trial embedded 120 articles in 2.76 to 2.79 seconds. CPU use was about 2.39 cores, with no quota throttling. The quota no longer throttles the model. The driver runs groups of three one-thread calls and waits for each group; it does not measure continuous full-pipeline scheduling. The machine was otherwise lightly loaded. It establishes capacity for the proposed replay profile, not full-pipeline throughput.

Keep ordinary per-article jobs. The existing settings meet the gate without a batching coordinator. The user has since approved one CPU and one inference as the default. CI uses that same default without a CPU override. Use the measured 3 CPU profile for the replay on this 12-core Docker host. Three CPUs are below its six-core worker budget. Other hosts must stay within half their available cores. No target or memory budget changed.

### The new one-CPU default

The user approved one CPU as the worker and migration default, with no CI CPU override. Compose and `.env.example` both resolve to that setting. The default still uses one embedding thread and one concurrent call. The replay profile remains separate.

Run `uv run --offline --no-sync python -m scripts.bench_embeddings` for the new default, without a CPU override. The same committed benchmark ran three 120-article trials on the rebuilt image. The [results](benchmarks/004-one-cpu.json) were 17.06, 14.17 and 14.88 articles/second, median 14.88. Each trial used about one CPU-second per elapsed second. The quota was `100000 100000`, with throttling in the last two trials. Peak sampled anonymous memory was 280,444,928 bytes, about 267 MiB, under 512 MiB. All outputs were materialized and validated, with no errors. This default still misses 30 articles/second; the approved 3 CPU replay profile remains the measured way to meet that gate.

The arm64 host exposed 12 cores to Docker. Its load averages were 8.98, 6.51 and 5.63 while local checks overlapped the beginning of the run. These trials measure the new default, not a simultaneous comparison with the earlier profiles or full-pipeline throughput. Setup and the three trials completed within the five-minute estimate.

## Step 4: recovery and stack checks

Measured on 2026-12-06. `uv run --offline --no-sync python -m scripts.replay_indexing --verify-restart` ran three repetitions at two checkpoints, before a vector write and between its commit and native acknowledgement. Each repetition covers normal operation, SIGKILL and SIGTERM. All [18 cases](benchmarks/004-recovery.json) finished with 16 articles and 16 current embeddings. Repeated discovery preserved articles, hashes, first-seen times and embeddings. The script checks the interrupted job's actual vector state at each checkpoint. This host run was not CPU-capped; its timings make no throughput claim.

`uv run --offline --no-sync python scripts/check_stack.py --runs 1` checked the same image under its 0.5 CPU and 512 MiB caps. Each of two [stack runs](benchmarks/004-stack.json) covered three cases: normal ingestion and both shutdown modes. The second verified the final image and verifier fixes. The worker's sampled peak anonymous memory was 363,044,864 bytes, about 346 MiB; Postgres used about 44 MiB and Grafana about 340 MiB. The final confirmation sampled about 344 MiB for the worker and 596 MiB for Grafana. All stayed within their budgets. Articles and completed indexing-job payloads survived Postgres restart; an existing trace survived LGTM restart.

The stack used a disposable fixture database to keep the checks separate from the local development data. One earlier attempt ran the two checks together; the stack's intentional Postgres restart interrupted the host replay. The recorded replay was rerun after the stack check completed. These small-corpus checks establish restart correctness and sampled resource use, not the final 100k-article targets. Integration tests separately cover a 260-article interrupted rebuild, ranked retrieval, producer links, indexing metrics and exporter failure.

The approved 3 CPU/3 inference profile also passed a [three-case stack check](benchmarks/004-three-stack.json). Its sampled worker peak was 409,403,392 bytes, about 390 MiB, under 512 MiB. Postgres and Grafana stayed under their existing caps. Data, job payloads and an existing trace survived the service restarts. A further [six recovery cases](benchmarks/004-three-recovery.json) checked both indexing checkpoints with three concurrent embeddings; all preserved 16 vectors and identical reruns.

After the PR review refactors, all [18 indexing recovery cases](benchmarks/004-review-recovery.json) again preserved 16 current embeddings and identical reruns. This host correctness run preceded the stack check, so its database restarts could not interrupt it.

The rebuilt image then passed all [nine default-profile stack cases](benchmarks/004-one-cpu-stack.json) at one CPU and 512 MiB, with no CPU override. Every case retained 16 vectors and identical reruns. The sampled whole-worker peak, including replay children and health probes, was 385,101,824 bytes, about 367 MiB. Postgres and Grafana also stayed within their caps. Article, job and trace persistence checks passed after service restarts. A temporary database kept these checks separate from the local development data.

## Step 3 PR 2: restart correctness on saved responses

Measured on 2026-12-06. The question is whether normal ingestion, SIGKILL and SIGTERM converge to the same articles and pending indexing jobs. This checks correctness on sixteen synthetic URLs backed by a saved NASA page. It does not measure the final scale targets.

Command: `uv run --offline --no-sync python scripts/replay_ingestion.py --verify-restart --output /tmp/news-search-replay.json`. The committed script defaults to three repetitions, alternating normal, hard-kill and graceful-stop cases. It creates and drops a separate local database for each case. The expected text hash comes from independently specified text, not from running extraction again.

The host is macOS on Apple silicon with 12 logical cores, Python 3.14.9 and Postgres 18.3-alpine in Docker. The initial load averages were 5.81, 4.36 and 3.52; other development work shared the machine. Each interrupted run pauses after eight article commits and before acknowledging the current fetch job. Recovery uses a 0.5-second stale threshold and a deliberate 0.6-second wait after SIGKILL. The deployed defaults remain 60 seconds with a minute recovery task.

All nine cases finished with 16 articles, 16 fetch jobs and 16 pending indexing jobs. Replaying the feed preserved the hashes, counts and original discovery times. SIGTERM drained its paused job before exit. SIGKILL left it running in Postgres; restarting requeued the same job, with no second article or index job.

| Case | Drain seconds, runs 1–3 | Median | Range | Recovery seconds, runs 1–3 |
|---|---|---:|---|---|
| baseline | 1.1956, 1.2340, 1.1718 | 1.1956 | 1.1718–1.2340 | — |
| crash | 0.9450, 0.9329, 0.9741 | 0.9450 | 0.9329–0.9741 | 1.1961, 1.1884, 1.2279 |
| graceful | 0.8008, 0.8048, 0.7354 | 0.8008 | 0.7354–0.8048 | — |

Drain time runs from worker start, or restart in the interrupted cases, until all sixteen fetch jobs are acknowledged. Restarted workers have only eight articles left to process. Recovery time runs from SIGKILL until the original job is requeued; its median is 1.1961 seconds, with a range of 1.1884–1.2279 seconds.

Time includes interpreter startup, extraction, local database writes and observation polling. Recovery also includes the deliberate stale-threshold wait. Resource bottlenecks were not profiled, so these numbers support no throughput comparison or tuning choice. Default-threshold recovery, process memory and the 100k-article workload remain unmeasured. The integration suite separately forces the shutdown grace period to expire and checks both requeueing and retention as a failed job at the attempt limit.

## Step 3 PR 3: Compose, telemetry and resource checks

Run `NEWS_FEED_URLS=http://fixtures:8000/feed docker compose --profile fixtures up -d --wait --build`, then `uv run --offline --no-sync python scripts/check_stack.py`. The script is committed. A full verification was estimated at 10–15 minutes including image setup; the images were cached. It uses Python 3.14.9, Postgres 18.3, LGTM 0.42.0 and the OpenTelemetry SDK 1.46.1 on an Apple Silicon developer host. Docker exposes 12 cores and about 7.75 GiB usable memory. The worker has a 0.5-core quota.

Three repetitions each cover normal ingestion, SIGKILL and SIGTERM on sixteen saved-response variants. Every case produced sixteen expected articles and indexing jobs. Rerunning discovery changed no hashes, counts or discovery times. Hard kills happen after the eighth article commit and before acknowledgement. The stale threshold is accelerated to 0.5 seconds, with a deliberate 0.6-second wait. Recovery time is not a prediction for the default 60-second threshold.

| Mode | Drain seconds, runs 1 / 2 / 3 | Median | Range |
|---|---|---:|---|
| baseline | 4.7261 / 4.5407 / 7.5822 | 4.7261 | 4.5407–7.5822 |
| crash | 4.0163 / 6.5969 / 4.1492 | 4.1492 | 4.0163–6.5969 |
| graceful | 6.2925 / 3.8377 / 3.9579 | 3.9579 | 3.8377–6.2925 |

Hard-kill recovery seconds were 3.8193, 6.1782, 3.8090; median 3.8193, range 3.8090–6.1782.

| Container | Sampled peak anonymous memory | Budget |
|---|---:|---:|
| worker | 225.9 MiB | 512 MiB |
| postgres | 37.0 MiB | 1536 MiB |
| grafana | 635.2 MiB | 1024 MiB |

Memory is the cgroup `memory.stat` field `anon`, not `docker stats` or file cache. The sampler reads all three containers and sleeps 0.2 seconds between samples; Docker command time adds to that interval. The worker peak includes the replay parent, child workers and health checks in the same container. These are sampled peaks, not the kernel's maximum. The script checks CPU quota and memory caps. Articles remained identical after restarting Postgres and LGTM, and the provisioned dashboard was available again.

Limits: this checks correctness and the local resource budgets on a small corpus. The host was shared and the integration suite ran during part of the measurement. Times include process startup, telemetry flushing and Docker control operations. No throughput bottleneck or SDK overhead was isolated. The final throughput, latency, freshness and scale targets remain unmeasured.

After the verifier review fixes, one additional repetition of all three modes passed with the final checks. It also compared pending indexing-job payloads across the Postgres restart and fetched an existing trace after LGTM restarted. The nine-run table above remains the measurement set.

The first Linux CI run passed all 45 integration tests, then hit the replay's 20-second deadline during cold startup. Its parent opened a database connection on each 0.02-second poll while sharing the worker's half-core quota. The parent now polls every 0.2 seconds to leave more CPU time for the child. The deadline and correctness checks stay unchanged. The table above predates this polling change.

PR #6 review changed the default telemetry export interval to 15 seconds. The measurement table used the earlier one-second interval. Backend and replay checks use one second for prompt feedback. These checks do not measure telemetry overhead per article or predict the cost of retaining all traces at the final scale.
