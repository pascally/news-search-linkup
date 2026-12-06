# Benchmarks

One section per measurement, written when a question needs a number. Each records the question, the command and committed script that ran it, the machine and versions, the number of runs and their spread, the limiting resource, and what the result does not cover.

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
