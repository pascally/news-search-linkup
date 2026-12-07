# 006 Final measurement

Status: accepted

## Goal

Measure the five targets in `AGENTS.md` on the local stack. Use one replay to build the 100,000-article index and test crash recovery.

## Two PRs

Start each implementation PR from an up-to-date `main`.

1. Freeze a sample of Newswire (CC BY 4.0) and include the existing eval articles at their expected URLs. Save the source revision, license, expected URL list and a script to prepare the bundle. Serve the saved text as local pages and list them in RSS. [Newswire dataset](https://huggingface.co/datasets/dell-research-harvard/newswire)
2. Measure with `news bench`. Run the real worker and API under their memory caps. Use the approved k6 tool to send search requests on schedule even when responses slow down. [k6 arrival rates](https://grafana.com/docs/k6/latest/using-k6/scenarios/executors/ramping-arrival-rate/)

## What to measure

- **Replay and recovery.** Start with an empty database. Give the replay worker half the Docker cores. On the 12-core host, use six CPUs and embed six articles at once. Use several local feed hosts and the short delay from the fixture replay script. Kill the worker with SIGKILL halfway through the replay while a job is running. Time how long it takes to finish after restart. Compare stored URLs with the expected list, check each article has a current vector and look for duplicate jobs. Report articles made searchable per second. Step 4's 43 per second measured embedding alone. Here the worker also fetches, extracts and stores each article.
- **Freshness.** After the bulk replay finishes and its queue drains, switch the worker back to its normal settings. Release new articles at 100,000 a day, about 1.2 a second. Keep the five-minute feed poll. Track the first minute of arrivals from the time each article appears in the feed until its vector is saved. Report the share searchable within ten minutes, with any still missing counted as late.
- **Search.** Keep ingestion running at that same target rate throughout the search tests. Use the same queries. Compare caps of 1, 2 and 4 concurrent searches at 20 searches a second. Warm up the API, then measure three 20-second holds per cap in rotating order. Report server p50 and p95 for successful searches and the share that gets 503, the busy response. p50 is the median. p95 is the time that 95% of searches finish within. With cap 4, raise the request rate in steps. Report the first rate where p95 reaches 200 ms or the server cannot keep up. Count other errors and missed sends separately.

## Time budget

Allow 58 minutes from setup through cleanup. Budget 5 minutes to unpack the corpus and start Compose, 39 for bulk replay and recovery, 12 for freshness, search load and `news eval`, and 2 to save results and clean up. After the first two minutes of replay, use the number of searchable articles to project the finish time. Reserve time for restart, the target-rate tests and cleanup. If the run cannot fit in one hour, stop and report the measured rate and unfinished checks. Stop collecting by minute 57 so cleanup fits under the hour.

## Out of scope

Keep the search cap at four by default. Leave tuning and scaling changes for step 7.

## Checks

| Command | Expected result |
|---|---|
| `news bench` | Save the run settings, all search and replay results, process memory and trace volume. Record the results in `docs/benchmarks.md` and fill the measured Status cells in `AGENTS.md`. |
| `news eval` | On the full index, find the expected articles in the top ten at the committed baseline. |
