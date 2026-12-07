# 005 Search API

Status: accepted

## One search

1. Check the query to reject invalid input before doing search work.
2. Turn it into numbers to find articles with similar meaning.
3. Search by words and meaning to get both kinds of match.
4. Merge the lists to return one ordered list of up to ten articles.

```text
Query -> Check -> Embed -> Two searches -> Merge -> Articles
```

Plan one PR of **600 to 850 lines outside tests**, so the API and command line arrive together. [Component choices](../components.md#components-for-step-5).

## Search flow

Make `GET /search?q=...` and `news search "..."` share one pipeline so their behavior stays the same. Require 1 to 500 trimmed characters to reject empty or oversized queries. Use HTTP 422 for invalid input and CLI exit code 2 so callers know to fix the query. Reuse step 4's embedder and index contracts to avoid another search implementation.

Candidates. Ask Postgres for the 50 best matches by words and the 50 closest by meaning, then keep the top 10 after merging. Taking 50 rather than 10 lets an article that ranks fairly well in both lists, without being top 10 in either, still win. 50 is a starting guess. Run the two queries one after the other: each takes milliseconds, so running them in parallel would add code for almost no gain.

Word search includes articles that match any query word after Postgres normalizes the words and drops filler words. This lets a paraphrase match an article even when it shares only part of its wording. Postgres ranks the matches with its built-in text search score and breaks ties by article ID.

Merging. Combine the two lists with reciprocal rank fusion: an article scores 1 / (60 + its position) in each list it appears in, and the scores are added, so articles found by both methods come first. The 60 stops first place from dominating: being 5th in both lists beats being 1st in only one. It is the standard default, and we don't tune it. Equal scores are ordered by article ID, so the same query always returns the same order.

Load result fields in one query to avoid a call per article. Keep the merged order so loading preserves the ranking. Return a JSON array with `title`, canonical `url` and UTC `first_seen_at`, using null for missing titles and `[]` for an empty index, so clients receive consistent fields. Use HTTP 500 or CLI exit code 1 for stage failures so callers see failure rather than partial results.

## Serving and overload

Use FastAPI for routing and validation to avoid writing them. Uvicorn is the HTTP server running FastAPI. Use one process so one counter covers every request. Start with `NEWS_SEARCH_CONCURRENCY=4` to bound work, then measure this provisional cap in step 6.

Return HTTP 503 for temporary unavailability as soon as the counter is full so excess requests never queue. Check and increment without pausing so two requests cannot claim the last place. Decrement in `finally` after work ends so errors and cancellation restore capacity.

Load the model once at startup to avoid reloading it per query. Use step 4's thread helper so model work does not block the server. A connection pool reuses open database connections to avoid reconnecting per query. Borrow them only for database reads so they remain available during embedding. Reuse step 4's setup and timeouts for consistent database handling.

Use `NEWS_SEARCH_DATABASE_URL` for search reads and startup checks so search can later use a database copy without code changes. Default it to `NEWS_DATABASE_URL` so both processes still use one database today.

Compose runs `news serve` from the worker image to keep one build. Use `NEWS_API_MEMORY=512m` to enforce the API budget. Check model files, schema and model compatibility at startup and through `news doctor --search` to catch setup errors before queries.

## Telemetry

Reuse step 3's telemetry for duration, outcome and stage spans under one root search span so slow queries show where time went. Keep exporter failures from breaking search so telemetry remains independent of results.

## Out of scope

Leave out pagination, filters, caching, auth and relevance tuning to ship one simple search path. Keep load testing in step 6 and smarter overload handling in step 7 so this step needs only one counter.

## Checks

| Command | Expected result |
|---|---|
| `make setup`, then `make check` | Check validation, fusion, API/CLI agreement, overload, capacity recovery and imports to catch regressions. |
| `make check-integration` | Check results, model mismatches, spans and exporter outages to verify the components work together. |
| `news eval` | Use about 20 paraphrases of more than ten distinct saved articles so top-ten matches are meaningful; compare with committed `eval/baseline.json` so regressions fail, without rewriting it. |
| `make check-stack` | Check results, traces and API anonymous memory under 512 MiB to verify the shared image and budget. |
