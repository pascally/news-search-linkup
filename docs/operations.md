# Operations

How to run, configure and inspect the system. The README keeps only the quick start; every setting, port, query and runbook step lives here. Each PR that adds a setting or an operational step updates this page.

## First setup

Run once, when the repository is created:

1. Check that `GH_TOKEN="$(gh auth token --user pascally)" gh api user --jq .login` returns `pascally`, and that `git config user.email` returns its noreply address. Otherwise stop.
2. `make setup`, then `make check`: both pass.
3. Create the private repository `pascally/news-search-linkup` with no README or licence, add it as `origin`, commit everything on `main` as "Initial commit: scaffold, rules and project skills", and push.
4. Turn on automatic deletion of merged branches.

## Settings

| Variable | Default | Effect |
|---|---|---|
| `NEWS_LOG_LEVEL` | `INFO` | Log detail: `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`. An invalid value makes `news doctor` exit with an error that says how to fix it |

`.env.example` lists the settings with their defaults.

## Health check

```sh
uv run news doctor
```

Prints JSON with the installed version, the loaded settings and the reachable services, and exits nonzero with a remedy when something is wrong.

## Services, ports and credentials

None yet: Postgres, the worker and local Grafana arrive with roadmap step 3.

## Inspecting the system

Step 1 parses saved feed responses offline. It adds no command, service or setting. Feed snapshots and their sources are listed in `tests/fixtures/feeds/README.md`.

For each parse, a parser problem or skipped entries produce one warning with the feed URL and all reasons. Usable entries are still returned. A response with no usable entries returns no items. A clean response produces no warning. There is no warning suppression across separate parses. JSON logs and trace IDs arrive with step 3.

Grafana queries, SQL inspection queries and recovery steps are added here by the PR that makes them possible.
