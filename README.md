# News search engine

A backend for ranked, text-only news search: articles come in from RSS feeds, and a search returns the most relevant ones. The focus is a reliable backend (ingestion, freshness, reliability, observability), then latency. Relevance is not tuned: better ranking can plug in later without touching ingestion. Multimodal search is future work.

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

## Roadmap

Detail per step: [docs/roadmap.md](docs/roadmap.md).

| # | Step | Status |
|---|---|---|
| 1 | RSS discovery | Built; saved feeds parse offline |
| 2 | Fetch and extract | Polite fetching and article extraction built |
| 3 | Storage, queue and worker; Compose, telemetry, local Grafana | Built; Compose, linked traces, JSON logs and local Grafana |
| 4 | Embeddings and index | Built |
| 5 | Search API | Built |
| 6 | Final measurement of the targets, including a crash during a full replay | |
| 7 | What was left out, scaling path, simplification pass | |

## Where to look

- [AGENTS.md](AGENTS.md): targets and working rules
- [docs/roadmap.md](docs/roadmap.md): what each step delivers
- [docs/architecture.md](docs/architecture.md): data flow and diagrams
- [docs/components.md](docs/components.md): choices per stage, and when to switch
- [docs/decisions.tsv](docs/decisions.tsv): decisions and why
- [docs/operations.md](docs/operations.md): settings, services, queries, runbook
- [docs/process.md](docs/process.md): how the project is built with a coding agent

## What was left out

Written at the end of the project (roadmap step 7).
