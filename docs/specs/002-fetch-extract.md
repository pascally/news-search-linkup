# 002 Fetch and extract

Status: accepted

## Goal

Deliver step 2 in two PRs. Merge polite fetching first, then open the extraction PR.

### PR 1: Polite fetching

Fetch article pages with an async `httpx` client behind a `Fetcher` protocol. Return the page bytes and final response URL. Parse robots rules with Protego, including RFC 9309's longest-match and wildcard rules. Pin HTTPX and Protego.

Configure the complete User-Agent header through `NEWS_FETCH_USER_AGENT`. Its default contact URL must be a public page. Use the same identity for every request and for robots rule selection.

Bound concurrent requests, request duration, response size and redirects with the settings below. A slow, failing or paused site must not block other sites.

Wrap each complete HTTP request in `asyncio.timeout`. The deadline covers the connection, response headers and full body read. Receiving another chunk does not reset it. Apply this to article and robots requests.

Check `robots.txt` before requesting an article, including after a redirect to another site. Cache the rules by scheme, hostname and port for up to 24 hours. Use the cached rules until they expire, then refresh them. A missing robots file allows access. A disallow rule or a failed robots request prevents the article request.

Space request starts to the same hostname by at least the configured minimum delay. Use a valid `Crawl-delay` for our user-agent when it is longer. Apply spacing to robots requests and redirect hops too.

When a site returns 429 or 503, report a fetch failure without retrying the article. If it includes a valid `Retry-After`, pause all new requests to that hostname, including robots requests and redirect hops. Accept both a delay in seconds and an HTTP date. Clamp the delay between zero and the configured maximum. Send nothing to that hostname until this capped pause ends. Report an invalid header with the fetch failure. Retrying the article belongs to step 3.

### PR 2: Extraction

Use a pinned version of `trafilatura` to extract article text. Take the title and canonical URL from its metadata. Disable reader comments. Resolve the metadata URL against the final response URL. If it is missing or is not a valid HTTP or HTTPS URL, use the final response URL. Remove the fragment and keep the query string.

`extract(page)` returns frozen `ExtractedContent` with the title, text, canonical URL and content hash. It knows nothing about feeds. Wiring combines that content with the original `FeedItem` to build a frozen `Article`, preserving the feed URL and `first_seen_at`. Hash the extracted text with SHA-256 after normalizing line endings and trimming surrounding whitespace. Missing article text is an extraction failure. Run extraction through `asyncio.to_thread` with the configured concurrency limit.

## Settings

These are provisional defaults, not measured limits. Expose them as environment settings and reject invalid values explicitly. The robots cache lifetime cannot exceed 24 hours. PR 1 adds the fetching and robots settings. PR 2 adds `NEWS_EXTRACT_CONCURRENCY`.

| Setting | Default |
|---|---|
| `NEWS_FETCH_USER_AGENT` | `news-search/0.1 (+https://github.com/pascally)` |
| `NEWS_FETCH_PER_SITE` | 2 concurrent requests per hostname |
| `NEWS_FETCH_TOTAL` | 8 concurrent requests in total |
| `NEWS_FETCH_TIMEOUT_SECONDS` | 10 seconds for the complete HTTP request through `asyncio.timeout` |
| `NEWS_FETCH_MAX_BYTES` | 5242880 bytes of decoded response data, or 5 MiB |
| `NEWS_FETCH_MAX_REDIRECTS` | 5 redirect hops |
| `NEWS_FETCH_MIN_DELAY_SECONDS` | 1 second between request starts to the same hostname |
| `NEWS_FETCH_MAX_RETRY_AFTER_SECONDS` | 300 seconds of pause per response |
| `NEWS_ROBOTS_CACHE_SECONDS` | 86400 seconds, or 24 hours |
| `NEWS_EXTRACT_CONCURRENCY` | 2 extractions at once |

## Out of scope

Feed polling, article retries, retry backoff, queues, storage and telemetry setup arrive in step 3. Step 2 enforces request spacing and server-requested pauses. It does not crawl links, bypass robots rules, add a CLI command or deduplicate stored articles.

## Checks

### PR 1: Polite fetching

| Command | Expected result |
|---|---|
| `uv run --offline --no-sync pytest -q tests/contract/test_fetcher.py` | The HTTP fetcher passes the contract tests with saved responses and an injected HTTP client. Tests cover success, redirects, HTTP errors, unsupported content and the response size limit. The whole-request deadline expires even if body chunks keep arriving within HTTPX's read timeout. No test reaches the network. |
| `uv run --offline --no-sync pytest -q tests/unit/test_http_fetcher.py` | Requests stay within the configured concurrency limits and minimum spacing. A longer `Crawl-delay` wins. Saved robots responses cover longest-match and wildcard rules, allowed and denied paths, a missing file and a failed request. Tests prove cache reuse and refresh after expiry, with separate rules for each scheme, hostname and port. Redirects obey the destination site's limits and robots rules. |
| Same fetcher unit tests, with an injected clock | Both 429 and 503 pause all new requests to the affected hostname when `Retry-After` is valid. Tests cover seconds, HTTP dates, past dates, invalid values and the maximum pause. Robots requests and redirect hops also wait. A paused site does not hold up a healthy site or occupy a global request slot while waiting. The failed article is not retried. Tests advance the clock without sleeping. |
| `uv run --offline --no-sync pytest -q tests/unit/test_config.py tests/unit/test_ingest_wiring.py` | Fetching and robots settings can be changed through the environment. The configured User-Agent reaches robots, article and redirect requests and selects the robots rules. Invalid settings fail explicitly. A robots cache lifetime above 24 hours is rejected. |
| `make check` | Formatting, lint, strict types, offline tests and the decision log check pass. Import checks cover each new folder. |

### PR 2: Extraction

| Command | Expected result |
|---|---|
| `uv run --offline --no-sync pytest -q tests/unit/test_process.py tests/unit/test_extract_wiring.py` | Saved copies of real article pages produce the expected text without navigation, footers or reader comments. Their sources are recorded. The title and canonical URL come from Trafilatura's metadata. Tests cover missing and invalid metadata URLs, redirects, fragments and query strings. Identical extracted text gives the same hash; changed text gives a different hash. Empty extraction fails explicitly. Extraction tests need only a page. Wiring builds immutable articles with their original discovery context. Extraction does not block the event loop or exceed its concurrency limit. |
| `uv run --offline --no-sync pytest -q tests/unit/test_config.py` | The extraction concurrency setting can be changed. Invalid values fail explicitly. |
| `make check` | All checks pass, including the fetching tests from PR 1 and import rules for the new extraction code. |

Each PR will update its diagrams in `docs/architecture.md`. It will record its dependency choices in `docs/components.md` and `docs/decisions.tsv`. New settings and failure behavior will go in `docs/operations.md`.
