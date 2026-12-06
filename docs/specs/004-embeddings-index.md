# 004 Embeddings and index

Status: accepted

## Goal

Postgres keeps a word index of each article. A job turns its title and first roughly 200 words into 384 numbers that capture meaning. Search later finds articles by matching words or by the closest numbers.

An embedding is a list of numbers used to compare the meaning of texts.

Use approved FastEmbed with local `sentence-transformers/all-MiniLM-L6-v2`, and pgvector inside Postgres. Plan **one PR, estimated at 800 to 1,100 lines outside tests**, including scripts and docs, excluding model assets and generated files. [Alternatives](../components.md#components-for-step-4).

## Why this design

- A generated column replaces Python word-indexing code. Postgres keeps it current with the article.
- One plain Procrastinate task per index job replaces a batch loop and reuses existing retries and recovery.
- Marking the job done after commit replaces one shared transaction for the embedding and job completion. Hash checks prevent stale writes; checking for an existing embedding makes reruns safe after a crash.
- Batch only if single-article embedding misses 30 articles a second. At that rate, 100k embeddings take about 56 minutes, leaving a few minutes for the rest of a replay within an hour.

## Word search

A `tsvector` is Postgres's list of normalized words and their positions in a document.

Use a stored generated column on `articles`, computed from the full title and body using English rules: lowercase words, remove common endings and drop filler words. A missing title means empty text. Postgres keeps it current, including direct SQL writes.

A GIN index maps each normalized word to matching articles, avoiding a full scan for selective queries.

Add GIN to the generated column; no Python job maintains it.

## Meaning search

A token is a piece of text read by the model, often part of a word.

Pass title followed by body to FastEmbed. It keeps at most 256 tokens, roughly 200 words total. Future queries use the same model and settings.

Keep the `Embedder` contract batch-shaped; each task passes one article. Share one model. Run it and collect its results inside bounded `asyncio.to_thread`. Default `NEWS_EMBED_CONCURRENCY` to one. Cancellation retains its permit until the thread finishes.

HNSW is an index that connects nearby embeddings, finding approximate closest matches without comparing every article.

Use cosine distance with HNSW. Store a nullable embedding, model name and dimension on `articles`; startup refuses mismatches. Model changes require rebuilding; dimension changes also require a migration. `Index` returns separate ranked word and vector lists of article IDs, without scores.

## Jobs and changes

Hash title and full body together for new saves. Changing either clears the embedding and queues a replacement in the article transaction. Leave existing hashes unchanged; the next save uses the new hash and re-embeds once. No hash data migration.

Skip missing articles, stale job hashes and current embeddings before inference. Hold no database connection while embedding. Write with one conditional `UPDATE` matching article ID and expected hash, and requiring an absent embedding. Store model metadata too. Zero rows means this work is no longer needed.

Commit, return, then let Procrastinate acknowledge. Reuse native retries and recovery. Keep linked traces with job/attempt attributes, embedding and write stages, outcomes and freshness from `first_seen_at`. Emit success after commit; retain 100% tracing.

## Setup, rebuild and benchmark

Pin packages, Postgres 18 and model assets. `make setup` prepares assets included in the image. Inference and tests load local files. `news doctor` reports missing assets or mismatches without loading the model on every probe.

With the worker stopped, `news index rebuild` clears embeddings and metadata, then queues one job per article in bounded pages. Preserve articles, word search and job history. Interrupted rebuilds are safe to rerun without refetching.

Commit a single-article benchmark under the worker's CPU, thread and memory limits. Run three times, allowing about 15 minutes including setup. Record throughput, spread and container anonymous memory in `docs/benchmarks.md`. Below 30 articles a second, propose the simplest batching for approval. Keep the memory budget and targets. The user approved measuring 3 CPUs and 3 concurrent single-article embeddings after the 0.5 CPU profile missed; it met the gate without batching. Retain portable defaults and document the measured replay profile.

## Out of scope

Search API and search CLI, rank fusion, relevance tuning, unmeasured batching, chunking, GPU serving, recrawling and online model migration.

## Checks

The PR adds these checks and updates diagrams and operations. Tests use saved fixtures without public services.

| Command | Expected result |
|---|---|
| `make setup`, then `make check` | Assets and contracts pass: title-before-body input, token limits, 384 finite numbers, cancellation, ranked retrieval and imports. |
| `make check-integration` | SQL updates maintain word search; GIN is usable. Title/body changes invalidate embeddings. Upgrade preserves old hashes; a later save re-embeds once. Stale and duplicate jobs cannot overwrite newer data. Rollback and model/dimension checks pass. |
| `uv run --offline --no-sync python -m scripts.replay_indexing --verify-restart` | Reruns and kills before commit or acknowledgement preserve embeddings without duplicates. Committed retries skip inference; native failed-job retry works. |
| `news index rebuild`, then drain the queue | Complete and interrupted rebuilds recover retrieval without refetching; word search stays available. |
| `uv run --offline --no-sync python -m scripts.bench_embeddings` | Three runs report throughput and memory under existing caps; below 30 articles a second triggers a proposal. |
| `make check-stack` | Existing Postgres data survives upgrade and restarts. Grafana shows indexing and freshness; exporter outages leave indexing working. |

No implementation starts before this spec is accepted.
