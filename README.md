# News search engine

A backend for text-only news search. It reads RSS feeds, indexes articles and returns ranked results. The focus is reliable ingestion and fresh articles, with traces and metrics to show where work slows down.

## Quick start

Needs Docker Compose, GNU Make 3.81 or later and [uv 0.13.5 or later](https://docs.astral.sh/uv/getting-started/installation/). No account or API key.

```sh
make setup
docker compose up -d --wait --build
docker compose run --rm --no-deps api search "Europa Clipper"
```

`make setup` installs Python 3.14.9 and the locked dependencies. `news doctor` checks configuration, database connectivity and schema readiness. Grafana is at [localhost:3000](http://localhost:3000/d/news-ingestion). See [operations](docs/operations.md) for settings, [search](docs/operations.md#search-api) and offline replay.

## Test

```sh
make check              # formatting, lint, security, types, offline tests, decision log
make check-integration  # tests that need local services
```

CI runs the same two commands on every PR and on `main`.

## Measured on 100,000 articles

- Search p95 was 35.5 and 42.8 ms at 20 searches a second while indexing (target: under 200 ms at 20 searches a second while ingesting). The two cold ramps first returned 503s at 80 and 40 searches a second.
- The completed replay took 29 min 34 s (target: 100,000 articles a day) and recovered all 100,000 articles without duplicates (target: nothing lost or duplicated). The latest retry stopped on a job claim timeout after restarting the worker.
- All 70 timed arrivals were searchable within ten minutes (target: 95% searchable within 10 minutes). Search found 17 of 20 known articles in the top ten.

[Benchmark method and limits](docs/benchmarks.md) · [Scaling path](docs/components.md)

## Where to look

- [Architecture](docs/architecture.md) and [operations](docs/operations.md).
- [How this was built](docs/process.md), [roadmap](docs/roadmap.md) and [decisions](docs/decisions.tsv).
- [Transcript of the build with the coding agent](docs/transcript.md)

## What was left out

- Recent-only retention can wait. The full index fit the local resource budget at 100,000 articles.
- Article recrawls would add publisher requests. The worker keeps one current article per canonical URL from the pages it fetches.
- Queued searches and per-client rate limits can wait. The API returns 503 when all four slots are busy.
- Passage vectors and a reranker would add work. The known-item check is enough for the current backend goal.
- Multimodal search, accounts, pagination, filters and result caching are outside the text-search POC.
