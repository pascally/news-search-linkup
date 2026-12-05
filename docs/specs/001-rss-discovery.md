# 001 RSS discovery

Status: accepted

## Goal

Parse saved copies of real news feed responses offline. Cover both RSS and Atom. Use `feedparser` with a pinned version.

Return a frozen `FeedItem` dataclass for each article. It holds the article URL, feed URL and `first_seen_at`. The caller supplies this discovery time in UTC. The publisher's date does not set it. Define the `Source` protocol in `collect/contract.py` and implement it in `collect/rss.py`.

Keep entries with a valid HTTP or HTTPS article URL, including entries recovered from a feed that `feedparser` flags. If no entries pass the URL check, return no items. Other feeds must still succeed.

For every feed, log at most one warning per parse. If `feedparser` flags the feed or entries are skipped, log one warning naming the feed URL and every reason. Include the parser's reported problem and each reason for skipping entries. A parse with neither problem produces no warning.

## Out of scope

Later steps will fetch feeds and article pages over HTTP, extract article text and poll feeds on a schedule. They will also add retries, queues, storage and telemetry. Step 3 will preserve the original `first_seen_at` across polls and restarts. This step adds no CLI command or second source implementation.

## Checks

| Command | Expected result |
|---|---|
| `uv run --offline --no-sync pytest -q tests/contract/test_source.py` | The RSS parser passes the source contract tests. Each item has its feed URL and the supplied UTC discovery time. Parsing the same response with the same time returns identical items. An empty valid feed returns no items. |
| `uv run --offline --no-sync pytest -q tests/unit/test_rss.py` | Saved responses from real RSS and Atom feeds produce the expected article URLs. Each test file records where it came from. Entries without a valid HTTP or HTTPS article URL are skipped. Tests cover a parser flag alone, skipped entries alone, both together and neither. Each parse logs at most one warning with the feed URL and every reason. A parse with neither problem logs none. The two cases below also pass. All tests run without network access. |
| `make check` | Formatting, lint, strict type checks, offline tests and the decision log check pass. Import checks cover the new `model.py` and `collect/` code. |

Add two test files for the unit tests:

- `tests/fixtures/feeds/flagged-recovered.xml` contains an unescaped `&` that makes the parser flag the feed. It includes valid and invalid article URLs. The parser returns only entries that pass the URL check. It logs one warning with the feed URL, the parser's reported problem and each reason for skipping entries. A healthy feed processed alongside it still succeeds.
- `tests/fixtures/feeds/flagged-empty.html` contains an HTML error page that makes the parser flag the response. It has no usable entries. The parser returns no items and logs exactly one warning with the feed URL and parser reason. A healthy feed processed alongside it still succeeds.

The implementation PR will update the diagrams for shared types and the source contract in `docs/architecture.md`. It will record the dependency choice in `docs/decisions.tsv`.
