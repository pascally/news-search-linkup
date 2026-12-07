# How this project is built

A coding agent writes most of the code. I specify, decide, review and merge; the agent implements, verifies and reports. The rules and the project's memory live in this repository, so every new agent session starts from the same context.

## Frame the work

I set the targets and budgets before the code. At 100,000 articles, aim for a search p95 below 200 ms at 20 searches a second while ingesting. Return 503 quickly on overload. Make at least 95% of new articles searchable within ten minutes, ingest 100,000 a day, and lose or duplicate nothing after a crash. The API and worker each get 512 MiB. The worker gets at most half the Docker cores.

Each target has a metric. The completed local measurements met all five. At 20 searches a second, p95 was 35.5 ms. The ramp saw no 503s through 60 a second. All 70 timed arrivals were searchable within ten minutes, with a median of 4 min 37 s. The completed replay took 29 min 34 s and recovered every article without duplicates after a halfway kill. A later retry stopped on a job claim timeout after restarting the worker. [Targets](../AGENTS.md#targets) · [Benchmark method and limits](benchmarks.md)

## From spec to merge

The roadmap gives each step a goal and a check for when it is done. I accept the short spec before the agent writes code. We keep one PR open at a time. CI runs the same checks as a local build, and the decision log names the options we turned down and the evidence we used.

```mermaid
flowchart TD
    spec["Draft the spec<br/>a few lines in docs/specs"]:::agent
    accept["Accept the spec<br/>in chat"]:::me
    build["Build<br/>checks first, then code, make check"]:::agent
    review["Pre-PR review<br/>fresh subagent, ponytail-review"]:::check
    ci["Pull request and CI<br/>same Make targets as local"]:::check
    walk["Walkthrough comment<br/>teach, code PRs only"]:::agent
    merge["Review and squash merge"]:::me
    ask["Stop and ask me<br/>anything outside the spec"]:::me

    spec --> accept --> build --> review --> ci --> walk --> merge
    build -.-> ask
    merge -. next spec .-> spec

    classDef me fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef agent fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    classDef check fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
```

I own the purple steps. The agent owns the green steps. Grey marks the checks and the pre-PR review.

## Plan for failure

- Feed tests cover damaged responses. Fetch tests cover slow servers, robots rules, and 429 or 503 responses with `Retry-After`. Permanent failures go straight to failed jobs. Temporary failures can retry.
- Replay checks cover a kill after a write commits and before its job is acknowledged. Stack checks also restart Postgres. A stale indexing job cannot overwrite a vector for newer text.
- Search caps concurrent requests and returns 503 when all slots are busy. The large replay also exposed a slow queue claim after a burst. The same statistics fix runs in the product when an index rebuild queues work.

Freshness came first in the dashboard. It measures the time from feed discovery to a saved vector. Logs carry trace IDs, spans show each stage, and job traces link to the trace that queued them. Metrics also cover outcomes, retries, failed jobs and search duration.

## Choose components before writing code

Feedparser, HTTPX, Protego and Trafilatura handle feeds, requests, robots rules and extraction. Procrastinate, Psycopg and Alembic use the same Postgres as articles and search. Saving an article and queuing its next job commit together. FastEmbed runs MiniLM locally. Postgres full-text search and pgvector return the candidates, FastAPI serves results, and OpenTelemetry and Grafana collect signals. k6 drives the benchmark.

Existing scale options come from a separate index queue, contracts for the replaceable stages and a separate search database URL. The component notes give a reason to consider alternatives such as Scrapy, a separate broker, Temporal, OpenSearch or PyTorch. [Components](components.md)

## Where the plan changed

- Keep valid links recovered from broken feeds. [Decision](decisions.tsv?plain=1#L13)
- Return only page content from extraction and attach the feed details in wiring. Share the worker's database pool, and check completion before fetching a retried article. [Extraction review](https://github.com/pascally/news-search-linkup/pull/3#discussion_r4813872994) · [Pool review](https://github.com/pascally/news-search-linkup/pull/4#discussion_r4816183110) · [Retry review](https://github.com/pascally/news-search-linkup/pull/5#discussion_r4816878959)
- Reduce indexing to one PR. Commit vectors before normal job acknowledgement and use the hash to guard repeat writes. Batching was slower in the half-CPU test. [Decisions](decisions.tsv?plain=1#L89-L93)
- Try any-word matching after the original word read missed every paraphrased query. Restore all-word matching when scoring thousands of partial matches slowed search at 100,000 articles. [Search review](https://github.com/pascally/news-search-linkup/pull/8#discussion_r4823186453) · [Decision](decisions.tsv?plain=1#L133)
- Refresh queue statistics in the product after a rebuild queues work. Give ready index jobs priority over fetch jobs so articles become searchable during the replay. [Decisions](decisions.tsv?plain=1#L128-L130)
- Widen HNSW to 800 to recover more known articles and size the Postgres cache to fit the 195 MiB vector index. [Decisions](decisions.tsv?plain=1#L136-L138)

## Limits

Search uses rank fusion and a known-item check. It found 17 of 20 articles in the top ten. Exact vector search found 18 and exceeded the latency target. The replay used short historical articles with a median of 133 words. That can make ingest and word search faster than on modern news. The README lists what we left out and why. [Benchmark corpus](benchmarks.md#step-6-replay-corpus)

## Feedback loops

```mermaid
flowchart TB
    subgraph code["Code loop: seconds"]
        direction LR
        edit["Edit"]:::agent --> check["make check<br/>format, lint, types, tests"]:::check --> fix["Fix first"]:::agent
    end
    subgraph pr["PR loop: minutes"]
        direction LR
        open["Open a PR<br/>one concern"]:::agent --> ci["CI<br/>same Make targets"]:::check --> merge["Merge<br/>only when green"]:::me
    end
    subgraph measure["Measure loop: when a question needs a number"]
        direction LR
        bench["Benchmark<br/>committed script"]:::agent --> vet["Benchmark check<br/>runs, spread, limiter"]:::check --> decide["I decide<br/>and log it"]:::me
    end
    subgraph lesson["Lesson loop: per mistake"]
        direction LR
        found["Mistake found<br/>me, CI or review"]:::check --> pattern["Pattern or one-off?"]:::agent --> guard["Add a guard<br/>type, lint or test"]:::agent
    end
    code ~~~ pr ~~~ measure ~~~ lesson

    classDef me fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef agent fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    classDef check fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
```

## What persists between sessions

| File | Answers |
|---|---|
| [`AGENTS.md`](../AGENTS.md) | What are the rules and targets? |
| [`docs/specs/`](specs) | What did I accept, before the code? |
| [`docs/roadmap.md`](roadmap.md) | What does each step deliver? |
| [`docs/decisions.tsv`](decisions.tsv) | What did I decide, and why? |
| [`docs/components.md`](components.md) | Which component per stage, and when to switch? |
| [`docs/architecture.md`](architecture.md) | How do the parts fit? |
| [`docs/benchmarks.md`](benchmarks.md) | What was measured, and how? |
| [`docs/operations.md`](operations.md) | How do I run, configure and inspect it? |
| [`retrospective.md`](retrospective.md) | What would I simplify, and which rule would have prevented it? |
