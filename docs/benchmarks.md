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
