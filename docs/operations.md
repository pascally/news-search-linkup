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
| `NEWS_FETCH_USER_AGENT` | `news-search/0.1 (+https://github.com/pascally)` | User-Agent header for every request and identity used to select robots rules |
| `NEWS_FETCH_PER_SITE` | `2` | Maximum active requests to one hostname |
| `NEWS_FETCH_TOTAL` | `8` | Maximum active requests across all hostnames |
| `NEWS_FETCH_TIMEOUT_SECONDS` | `10` | Deadline for each complete HTTP request, including connection, headers and body |
| `NEWS_FETCH_MAX_BYTES` | `5242880` | Maximum decoded bytes per response, or 5 MiB |
| `NEWS_FETCH_MAX_REDIRECTS` | `5` | Maximum redirect hops; zero disables redirects |
| `NEWS_FETCH_MIN_DELAY_SECONDS` | `1` | Minimum time between request starts to the same hostname |
| `NEWS_FETCH_MAX_RETRY_AFTER_SECONDS` | `300` | Maximum pause taken from one 429 or 503 response |
| `NEWS_ROBOTS_CACHE_SECONDS` | `86400` | Robots cache lifetime, at most 24 hours |
| `NEWS_EXTRACT_CONCURRENCY` | `2` | Maximum extraction jobs running in threads through one processor |

`.env.example` lists the settings with their defaults.

Fetch limits are provisional defaults, not measured capacity. Counts must be positive integers, except the redirect limit may be zero. Durations must be positive finite numbers. Invalid values make `news doctor` exit with a remedy. The library reads the environment through `load_config`; it does not load `.env` files itself.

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

## Polite fetching

Step 2's first PR adds a Fetcher library, not a running worker or a new CLI command. `open_fetcher` in `wiring/ingest.py` owns one HTTPX client and returns the Fetcher contract. Reuse that context for the worker lifetime so concurrent articles share site limits, robots rules and cooldowns. Step 3 will provide that worker.

`NEWS_FETCH_USER_AGENT` sets the complete User-Agent header. The default links to the repository owner's public GitHub profile, so publishers can identify the operator without access to this private repository. When running it yourself, set your crawler name and a public contact page that you maintain. Check that the page opens without signing in.

For example, set `NEWS_FETCH_USER_AGENT='my-news-bot/1.0 (+https://your-public-site/contact)'` with your own reachable URL. The value must contain printable ASCII characters on one line, with no leading or trailing whitespace. `news doctor` reports the loaded value or explains how to fix an invalid one. Pass `config.fetch_user_agent` as the `user_agent` keyword to `open_fetcher`. The same value identifies article requests, robots requests and redirect hops, and selects the matching robots rules.

Articles, robots requests and redirect hops all use the same gate. Waiting for site spacing or a cooldown holds no global request slot. An `asyncio.timeout` covers each network request through the final body chunk. Redirect hops each make a new request under the destination's policy.

Protego 0.7.0 parses robots rules. The cache is separate for each scheme, hostname and port. Missing robots files, HTTP 404 or 410, allow access. Other HTTP failures, network failures, invalid UTF-8 or an unsupported robots content type block the article. Robots responses must be `text/plain`; article responses must be `text/html` or `application/xhtml+xml`.

Cache age starts when the robots response arrives. The fetcher checks freshness again after waiting for a site or request slot. Protego parsing and permission checks run in threads, with at most `NEWS_FETCH_TOTAL` jobs at once. If that work outlasts the cache lifetime, the fetch fails with a cache reason. A cache lifetime too short for the site's required spacing also fails. Increase `NEWS_ROBOTS_CACHE_SECONDS`, within its 24-hour limit, to allow that spacing.

The longer of our configured minimum and a known `Crawl-delay` spaces requests. Cached crawl delays apply to robots refreshes too. Where several origins share one hostname, the longest known delay wins. A refreshed shorter delay applies after the previous spacing interval has ended.

A 429 or 503 can pause all new requests to that hostname through `Retry-After`. Seconds and HTTP dates are accepted. Past dates mean no extra pause. The configured maximum caps long pauses. An invalid value appears in the fetch failure. The failed article is not retried. The worker will own retries in step 3.

`FetchError` carries the URL, reason and optional HTTP status. Each failed public fetch logs one warning naming its source. Cancellation releases network capacity and propagates to the caller. If robots work is already running in a thread, cancellation waits for it to finish before releasing its CPU slot. State is local to this fetcher instance; it is not preserved across restarts. JSON logging, traces and dead letters arrive with step 3.

## Article extraction

Step 2's second PR adds extraction functions and a callable made by `build_extractor(config.extract_concurrency, logger)`. Create that callable once and reuse it for all articles in a worker. It accepts a `FetchedPage` and its original `FeedItem`. The worker itself arrives in step 3.

`extract(page)` returns `ExtractedContent` with only the page's title, text, canonical URL and content hash. It accepts no feed item. After the thread returns, the bounded callable combines that content with the original `FeedItem` to build the `Article`.

Trafilatura 2.4.0 reads the saved HTML bytes without fetching other resources. It supplies the article text, title and metadata URL. Reader comments are disabled. The title can be absent, represented by `None`. Missing or blank article text raises `ExtractionError`. The bounded callable logs one warning with the page URL and reason, then propagates the failure.

The metadata URL is resolved against the final response URL. A missing or invalid HTTP or HTTPS URL falls back to that response URL. Fragments are removed and query strings are kept. Trafilatura can discard or normalize metadata before returning it; extraction uses its returned value rather than parsing the HTML again.

The content hash is SHA-256 of UTF-8 text after converting CRLF and CR line endings to LF and trimming surrounding whitespace. Interior spaces are kept. The returned `Article` retains the extracted text, feed URL and original discovery time. Its fields cannot be changed.

Extraction runs through `asyncio.to_thread`, so the event loop remains available and the calling context follows the work. The configured concurrency must be a positive integer. Cancellation waits for a running thread to finish before releasing its slot, including when cancelled again. Cancelling queued work starts no extraction. CPU and memory capacity remain unmeasured; the default is provisional.

Saved pages and their sources are in `tests/fixtures/pages/README.md`. Replaying them with a new processor produces the same articles and content keys. Storage, retries and the crash-and-restart worker check arrive in step 3.
