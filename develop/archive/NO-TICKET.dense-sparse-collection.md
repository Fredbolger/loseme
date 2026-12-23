---
ticket: NO-TICKET
title: Dense and sparse vector collection without ColBERT
status: archived
scope: python
decision: NO-TICKET.vector-storage-size
affects: [develop/specs/search.md]
supersedes: []
created: 2026-12-11
archived: 2026-12-20
---

# Dense and sparse vector collection without ColBERT

## Motivation
The vector database has grown to hundreds of gigabytes. Nearly all of it is
BGE-M3's ColBERT output: one 1024-d vector per token, about 1.1 MB per chunk,
stored with an HNSW index and int8 copies in RAM. Search uses ColBERT only to
rerank the fused dense + sparse pool. NO-TICKET.vector-storage-size chose
option B: drop the stored ColBERT vectors and later rerank at query time with
a multilingual cross-encoder on the CPU (NO-TICKET.cpu-reranker). This change
is the first half, which is also option A, the fallback. It adds a dense +
sparse collection, searches it by weighted RRF, and migrates the existing
vectors on the CPU, without re-embedding.

The evaluation set and baseline exist (NO-TICKET.search-eval-set), and query
embedding on the CPU now takes about 82 ms (NO-TICKET.bgem3-batch-probe).
That leaves room for the reranker that follows.

Update 2026-12-20: no multilingual reranker met the 1-second limit without
hurting quality (M4). As the decision foresees, A alone remains, and the
reranker change is not created (user, 2026-12-20). A search instead keeps
only the best chunk of each document part, which recovers part of the
quality lost with ColBERT (M5).

## Scope
In scope:
- A new vector storage mode `qdrant-dense-sparse` with its own Qdrant
  collection `chunks_dense_sparse`: one dense vector (1024-d, cosine) and one
  sparse vector per chunk, the same payload as today, no ColBERT.
- Search in that mode: weighted RRF of a sparse and a dense prefetch with
  the same weights and pool size as today, without a rerank step.
- A migration command that copies dense and sparse vectors plus payloads
  from the hybrid collection `chunks` into `chunks_dense_sparse` on the CPU,
  keeping point IDs. It can be re-run and resumed, and leaves `chunks`
  untouched.
- The maintenance tools and the chunk statistics route read the collection
  of the configured storage mode instead of a hard-coded `chunks`.
- README: the new mode, the migration and how to switch back.
- Measuring on the GPU machine: eval quality and CPU latency against the
  baseline, and the disk size of both collections.
- Added 2026-12-20: search results hold at most one chunk per document part,
  in every storage mode (M5).

Out of scope:
- The query-time reranker (NO-TICKET.cpu-reranker): dropped, see the update
  in Motivation.
- Deleting the old `chunks` collection or the unused `centroids` collection.
  Both are kept until the decision is confirmed on the Ryzen.
- Skipping the ColBERT computation in the embedding provider. The store
  ignores the ColBERT output; computing it costs little next to the model's
  forward pass. It matters once the GPU worker sends vectors over the LAN
  (NO-TICKET.three-tier-split).
- Changing the default storage mode in `.env.server.example`
  (`qdrant` with MiniLM): BGE-M3 users switch explicitly.
- `server/scripts/clean_qdrant.py`, a one-off ColBERT compaction script.
  It is unused, and C was rejected in the decision. Removing it can go to
  the roadmap.

## Delta

### develop/specs/search.md (NEW SPEC)

#### Purpose
How the server stores chunk vectors and ranks chunks for a search query.
This spec covers the BGE-M3 storage modes. The living spec of the whole
search capability (sessions, cache, chat) follows with the living-specs work.

#### ADDED

##### SEARCH-001: Dense and sparse retrieval without per-token vectors
With the vector storage mode `qdrant-dense-sparse`, the server stores for
each chunk one dense vector and one sparse vector from BGE-M3, and no
per-token (ColBERT) vectors. A search runs a dense and a sparse nearest-
neighbour search over a pool of `max(3 × top_k, 100)` chunks each. It fuses
both result lists by weighted reciprocal rank fusion (dense weight 0.5,
sparse weight 0.3) and returns the best `top_k` chunks of the fused list.
The dense search is exact: it compares the query with every stored dense
vector at full precision, so its results do not depend on how the
approximate index was built (added 2026-12-20, M5).

**Rationale:** per-token vectors made up nearly all of the storage; see
NO-TICKET.vector-storage-size.

**Scenarios:**
- Given the mode `qdrant-dense-sparse` and an indexed chunk
  When its vectors are stored
  Then the collection holds a dense and a sparse vector for it and no per-token vectors.
- Given chunk A ranked first by the dense search and chunk B ranked first by the sparse search
  When the results are fused
  Then A ranks above B (dense weight 0.5 > sparse weight 0.3).
- Given a query whose embedding has no sparse weights
  When it is searched
  Then the search fails with an error instead of returning dense-only results.

##### SEARCH-002: Migrating vectors from the hybrid collection
An operator can copy all chunks of the hybrid collection into the
dense-sparse collection without computing embeddings. Each copied chunk keeps
its point ID, its dense and sparse vectors, and its payload. The hybrid
collection is not changed. Running the migration again copies the chunks
again and creates no duplicates. A migration that was interrupted can be
resumed and goes on from where it stopped. At the end the command reports
how many chunks each collection holds.

**Scenarios:**
- Given a hybrid collection with 3 chunks
  When the migration runs
  Then the dense-sparse collection holds the same 3 point IDs with identical dense vectors, sparse vectors and payloads
  And the hybrid collection still holds its 3 chunks with their ColBERT vectors.
- Given a completed migration
  When it runs again
  Then the dense-sparse collection still holds 3 chunks.
- Given a migration interrupted after the first batch
  When it is resumed
  Then it continues after that batch and ends with all chunks copied.

##### SEARCH-003: Maintenance tools use the active collection
The orphan audit, the chunker repair and the chunk statistics read and
change the collection of the configured storage mode: `chunks` for `qdrant`
and `qdrant-hybrid`, `chunks_dense_sparse` for `qdrant-dense-sparse`.

**Scenarios:**
- Given the mode `qdrant-dense-sparse`
  When the orphan audit runs with `--delete`
  Then it deletes orphan points from `chunks_dense_sparse` and leaves `chunks` unchanged.

##### SEARCH-004: One result per document part
A search returns for each document part only its best-ranked chunk. It ranks
a pool of `5 × top_k` chunks in the configured storage mode, keeps the first
chunk of each document part in rank order, and returns up to `top_k` of them.
Fewer than `top_k` results come back when the pool holds fewer document
parts. This applies to `POST /search` and `POST /search/chat` in every
storage mode.

**Rationale:** several chunks of one document otherwise take up the top
ranks; keeping one recovered a query lost without ColBERT (M4).

**Scenarios:**
- Given chunks ranked c1 (part P), c2 (part P), c3 (part Q), c4 (part R)
  When a search runs with `top_k` 2
  Then it returns c1 and c3.
- Given a pool holding only chunks of part P
  When a search runs with `top_k` 5
  Then it returns one result, the best chunk of P.

## Design
Follows NO-TICKET.vector-storage-size ("Resulting changes":
dense-sparse-collection).

- **Store**: a new `QdrantVectorStoreDenseSparse` in
  `server/storage/vector_db/qdrant_store_dense_sparse.py`. It implements the
  same interface as the hybrid store, and its `search` is the hybrid store's
  inner prefetch made the outer query: two prefetches (sparse, dense) and a
  weighted `RrfQuery`, limited to `top_k`. `add` requires dense and sparse,
  and ignores `colbert_vec`. The collection gets the dense vector with
  int8 scalar quantization kept in RAM, as the decision describes for
  today's collection, and the sparse index on disk. It creates no
  centroids collection. The sparse-vector conversion moves into a shared
  helper used by both stores.
- **Wiring**: `build_vector_store` accepts `qdrant-dense-sparse` (BGE-M3
  only, like `qdrant-hybrid`). A function `vector_collection_name()` in
  `wiring` maps the storage mode to its collection. The two maintenance
  scripts and the chunk statistics route use it.
- **Migration**: `python -m scripts.migrate_dense_sparse` in the server
  container scrolls `chunks` with the `dense` and `sparse` vectors and the
  payload, in batches of 256, and upserts each batch into
  `chunks_dense_sparse` with the same IDs. It creates the target collection
  if missing. After each batch it writes the scroll offset to a progress
  file (default `/var/lib/loseme/metadata/migrate_dense_sparse.offset`, in
  the metadata volume), so `--resume` continues there. Without `--resume`
  it starts from the beginning; upserts by ID make that safe. It ends by
  printing both point counts. It runs with the server stopped or idle:
  chunks added to `chunks` during the copy are only picked up by a later
  run.
- **Switching**: set `LOSEME_VECTOR_STORAGE=qdrant-dense-sparse` and restart.
  Switching back to `qdrant-hybrid` works as long as `chunks` exists, but
  chunks indexed in the meantime exist only in the new collection.
- **Tests**: Qdrant's in-memory client (`QdrantClient(":memory:")`)
  supports named dense and sparse vectors, multivectors and weighted RRF.
  The store and the migration are therefore tested against it without a
  server.

Alternatives considered:
- A flag on the hybrid store instead of a new class: the search query
  differs in its structure (no outer ColBERT query), and two small classes
  are clearer than branches in one.
- Migrating into the same collection by deleting the ColBERT vector: Qdrant
  cannot drop a named vector from an existing collection, and it would make
  the change irreversible before the Ryzen check.
- Re-embedding instead of copying: needs the GPU machine for hours and
  gives the same vectors.

## Milestones

### M1: Dense-sparse store and search (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] With `qdrant-dense-sparse`, adding a chunk stores a dense and a sparse vector and no ColBERT vector in `chunks_dense_sparse` (SEARCH-001); covered by a test in `tests/test_vector_store.py` against Qdrant's in-memory client
- [x] Search fuses dense and sparse results with weights 0.5/0.3: a chunk ranked first by dense ranks above one ranked first by sparse (SEARCH-001); covered by a test
- [x] Searching with an embedding that has no sparse weights raises an error (SEARCH-001); covered by a test
- [x] `build_vector_store` returns the new store for `qdrant-dense-sparse` and rejects it for a non-BGE-M3 model; covered by a test

**Implementation Details:**
- `server/storage/vector_db/qdrant_store_dense_sparse.py`: `QdrantVectorStoreDenseSparse`, collection `chunks_dense_sparse`. The collection holds dense (1024, cosine, int8 scalar quantization in RAM) and sparse (index on disk). `collection_config()` and `ensure_collection()` are module functions, so the migration (M2) creates the same collection. Point IDs are derived from the chunk ID exactly as in the hybrid store.
- Search is the hybrid store's inner prefetch moved up to the outer query: sparse and dense prefetches with `max(3 × top_k, 100)` each, and a weighted `RrfQuery` (sparse 0.3, dense 0.5), limited to `top_k`.
- Unlike the hybrid store, the new store loads no embedding model (the vector size is the constant 1024) and runs no legacy vector migrations (001–005: payload backfills and centroids). Migrated points already carry their backfilled payloads, and new points are written complete.
- `export` raises `NotImplementedError`. The hybrid store's export is broken too: `qdrant-client` has no `export_collection`, so `/database/export-vector-store` already fails today.
- `server/storage/vector_db/sparse.py`: `to_qdrant_sparse`, the sparse conversion moved out of the hybrid store, which now delegates to it.
- `server/wiring.py`: `build_vector_store` accepts `qdrant-dense-sparse`, only with `bge-m3`.
- `tests/test_vector_store.py`: 8 new tests against `QdrantClient(":memory:")`, which supports named dense and sparse vectors and weighted RRF:
  - storage without ColBERT
  - fusion order with the weights, and the reverse order with the weights swapped
  - an error without sparse weights
  - removing chunks
  - building the store through the wiring, and rejecting it for another model
  - the sparse conversion
- Verified non-vacuous: without the wiring change, 2 tests fail; with equal RRF weights, 1 fails.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 301 passed. Full suite 385 passed, 19 failed, 1 collection error; the failures and the error are the same as before.

### M2: Migration command (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] Migrating a hybrid collection of 3 chunks copies identical IDs, dense vectors, sparse vectors and payloads, and leaves the source with its ColBERT vectors (SEARCH-002); covered by a test in `tests/test_migrate_dense_sparse.py` against Qdrant's in-memory client
- [x] Running the migration twice leaves 3 chunks in the target (SEARCH-002); covered by a test
- [x] After a run interrupted following the first batch (batch size 2), `--resume` continues from the saved offset and completes the copy (SEARCH-002); covered by a test
- [x] The command prints the point counts of both collections; covered by a test
- [x] The README describes the new storage mode, the migration command and switching back

**Implementation Details:**
- `server/scripts/migrate_dense_sparse.py`: `migrate()` and the `main` CLI (`--source`, `--target`, `--batch-size` default 256, `--progress-file`, `--resume`; exit code 2 if the source collection is missing). It scrolls the source with only the `dense` and `sparse` vectors, so ColBERT is never read, and upserts each batch with the same IDs and payload. It creates the target through the store's `ensure_collection`, so the configuration is identical.
- Progress: after each batch except the last, the next scroll offset (a point ID) is written atomically, through a temp file and rename, to `/var/lib/loseme/metadata/migrate_dense_sparse.offset`, in the metadata volume. A completed run removes the file. `--resume` without a file starts from the beginning.
- Beyond the criteria: points without a dense or sparse vector are skipped and counted, and the command reports them. A missing source collection gives a clear error.
- README: the storage-mode table under "Embedding Models", a section "Moving from `qdrant-hybrid` to `qdrant-dense-sparse`" (stop the server, run the migration, switch the setting, switch back), and the maintenance-scripts row.
- `tests/test_migrate_dense_sparse.py` (5 tests, added to the unit list of `run_tests.sh`) runs against Qdrant's in-memory client with a hybrid collection of 3 chunks:
  - copy with identical IDs, vectors and payloads; the source keeps its ColBERT vectors
  - a re-run creates no duplicates
  - an interruption in the second batch (batch size 2), then a resume that copies only the remaining chunk
  - the printed counts
  - the error for a missing source
- Verified non-vacuous: ignoring the saved offset fails the resume test; copying all vectors, ColBERT included, fails 4 tests.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 306 passed. Full suite 390 passed, 19 failed, 1 collection error; the failures and the error are the same as before.
- Possible issue in the Docker image: the paperless-filter-or change saw `tests/test_search_eval.py` fail on a `scripts` package name clash when collected together with other unit files there. This test also imports from `scripts`; not checked in the image.

### M3: Maintenance tools use the active collection (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `vector_collection_name()` returns `chunks` for `qdrant` and `qdrant-hybrid` and `chunks_dense_sparse` for `qdrant-dense-sparse`; covered by a test
- [x] The orphan audit, the chunker repair and the chunk statistics route use `vector_collection_name()`; no hard-coded `"chunks"` collection name remains in them (SEARCH-003); checked by a test that the audit with `--delete` under `qdrant-dense-sparse` deletes only from `chunks_dense_sparse`, and by `grep`

**Implementation Details:**
- `server/wiring.py`: `vector_collection_name()` returns `chunks_dense_sparse` for `qdrant-dense-sparse` and `chunks` otherwise.
- `api.app.audit_orphan_chunks`: the collection is resolved when the audit runs and logged at the start; the module constant is gone. `api.app.repair_chunker_migration` and the chunk statistics route (`GET /chunks/stats/distribution`) call `vector_collection_name()` instead of a constant.
- Beyond the criterion: `scripts.inspect_chunks`, the fourth maintenance tool in the README table, also hard-coded `chunks` and now uses the function.
- `grep` after the change: `"chunks"` as a collection name is left only where it is meant literally: the `qdrant` and `qdrant-hybrid` stores, the migration's source, and `scripts/clean_qdrant.py` (out of scope).
- `tests/test_vector_store.py`: 4 tests, 3 for the mapping and 1 for the audit. The audit test uses an in-memory Qdrant with both collections, each holding one known and one orphan point; `--delete` under `qdrant-dense-sparse` removes the orphan from `chunks_dense_sparse` only. Verified non-vacuous: with the old audit module the test fails (the orphan stays in `chunks_dense_sparse`).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 310 passed. Full suite 394 passed, 19 failed, 1 collection error; the failures and the error are the same as before.

### M4: Migrate and measure on the GPU machine (Status: ✅ DONE)
The user runs the migration on the GPU machine, switches the storage mode
and runs the eval.

**Acceptance Criteria:**
- [x] The migration reports the same point count for `chunks` and `chunks_dense_sparse` (manual)
- [x] The disk size of both collections is recorded and `chunks_dense_sparse` is at least ten times smaller (manual)
- [x] An eval run with `--cpu-only --compare` against the CPU report of NO-TICKET.bgem3-batch-probe (`20261209-151806-cpu.json`) is recorded with quality and latency; the user judges whether the quality change is acceptable as an interim state until the reranker (manual)
- [x] An eval run with the GPU is recorded the same way (manual)

**Implementation Details:**
- Migration (user, 2026-12-11, GPU machine): `chunks_dense_sparse` was created and filled. Re-run on 2026-12-20 (commit `2ed9096`): both collections hold 85,283 points.
- Disk size (`du` in the Qdrant container): `chunks` 111 GB, `chunks_dense_sparse` 1.2 GB, about 90 times smaller. Also present: `centroids` 79 MB, and `chunks1` 9.9 GB, a leftover of `clean_qdrant.py` (option C experiment), unused.
- Eval with `qdrant-dense-sparse` against the hybrid reports (15 queries):

  | | hybrid (ColBERT) | dense + sparse, CPU | dense + sparse, GPU |
  |---|---|---|---|
  | hit@1 | 0.333 | 0.267 | 0.333 |
  | hit@5 | 0.733 | 0.467 | 0.467 |
  | hit@10 | 0.733 | 0.600 | 0.600 |
  | MRR@10 | 0.486 | 0.382 | 0.416 |
  | p50 | 82 ms CPU / 70 ms GPU | 91 ms | 18 ms |

  Lost from the top 10 on both devices: `example-fairphone-battery`, `example-mieterhoehung`. hit@1 differs between CPU and GPU (float32 vs float16 query embedding decides one close rank-1 race). `model_load_ms` reads 0 (follow-up).
- The user chose to try alternatives before accepting the drop. `server/scripts/eval_variants.py` (tests in `tests/test_eval_variants.py`) runs many variants on the same query embeddings in one process: fusion weights, DBSF, pool size, dense or sparse alone, per-document dedup, and cross-encoder rerank of the fused pool with pool size, max length and int8 options. It loads cross-encoders with plain `transformers`, because `sentence_transformers` fails to import in the image (follow-up). Results on the GPU machine's CPU (14 torch threads; query embedding 76–90 ms not included in p50), against the reference `hybrid-colbert` at hit@1/5/10 0.333/0.733/0.733, MRR 0.486, 22 ms:

  | Variant | hit@1 | hit@5 | hit@10 | MRR | p50 |
  |---|---|---|---|---|---|
  | dense + sparse RRF (current) | 0.267 | 0.467 | 0.600 | 0.383 | 10 ms |
  | other RRF weights, pool 30/300 | 0.267–0.400 | 0.467 | 0.600 | 0.38–0.45 | 3–15 ms |
  | DBSF | 0.200 | 0.467 | 0.533 | 0.294 | 10 ms |
  | dense only | 0.267 | 0.600 | 0.667 | 0.374 | 7 ms |
  | sparse only | 0.200 | 0.200 | 0.200 | 0.200 | 1 ms |
  | current + dedup | 0.333 | 0.467 | 0.667 | 0.425 | 3 ms |
  | dense only + dedup | 0.267 | 0.667 | 0.667 | 0.377 | 2 ms |
  | rerank bge-reranker-v2-m3, pool 30 | 0.333 | 0.600 | 0.733 | 0.417 | 15.7 s |
  | same, int8, 256 tokens | 0.267 | 0.667 | 0.733 | 0.423 | 7.4 s |
  | rerank mmarco-mMiniLMv2-L12, pool 30, int8, 256 tokens | 0.133 | 0.533 | 0.733 | 0.320 | 820 ms |
  | rerank mmarco, pool 20, int8, 256 tokens | 0.133 | 0.533 | 0.667 | 0.295 | 544 ms |
  | rerank jina-reranker-v2-base-multilingual, pool 30 | 0.333 | 0.533 | 0.600 | 0.402 | 60 s |

- Findings:
  - No fusion setting recovers the two lost queries.
  - The sparse vectors add noise: dense alone beats the fusion.
  - Keeping one chunk per document recovers `mieterhoehung`.
  - `fairphone-battery` sits at fused ranks 20–30 and comes back only with a reranker on a pool of 30.
  - The only reranker that matches ColBERT's hit@10 within 1 s on this CPU (mmarco, int8) makes the top ranks worse (hit@1 0.133, MRR 0.320).
  - bge-reranker-v2-m3 holds quality but takes 7–16 s.
  - The ColBERT rerank is both the best and the fastest; its only cost is storage.
  - With 15 queries, one query moves hit@k by 0.067.
- Search results from the Next.js client are grouped per document (`mergeByPart`) from the 10 chunks it requests. Repeated chunks of one document therefore already shorten the visible list today, in every storage mode.
- Judgment (user, 2026-12-20): accepts option A with per-document dedup (about one query fewer in the top 10 and MRR about 0.06 lower than ColBERT) in exchange for 1.2 GB instead of 111 GB. No reranker; the dedup becomes M5.

### M5: One result per document part (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] A search keeps only the best-ranked chunk of each document part and returns up to `top_k` of them, in rank order (SEARCH-004); covered by a test in `tests/test_search_dedup.py`
- [x] The store is asked for a pool of `5 × top_k` chunks (SEARCH-004); covered by a test
- [x] A pool with fewer document parts than `top_k` returns fewer results (SEARCH-004); covered by a test
- [x] The dense search of `qdrant-dense-sparse` is exact and ignores the int8 copies (SEARCH-001); covered by a test in `tests/test_vector_store.py`
- [x] An eval run with `qdrant-dense-sparse` and `--cpu-only --compare` against the CPU report of NO-TICKET.bgem3-batch-probe (`20261209-151806-cpu.json`) is recorded; hit@10 is at least 0.667, as in the variant experiment (manual)

**Implementation Details:**
- `server/api/app/routes/search.py`: `_run_vector_search` asks the store for `DEDUP_POOL_FACTOR` (5) × `top_k` chunks and keeps the first chunk per `document_part_id` (falling back to `source_path`, then the chunk ID), up to `top_k`. It is used by `POST /search`, `POST /search/chat`, the session refresh and `scripts.eval_search`. It sits in the route, not in a store, so it applies to every storage mode and the eval measures it directly.
- `tests/test_search_dedup.py` (3 tests, added to the unit list of `run_tests.sh`) runs `_run_vector_search` with a fake store. Verified non-vacuous: without the route change all 3 fail.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 316 passed. Full suite 400 passed, 19 failed, 1 collection error; the failures and the error are the same as before.
- Eval on the GPU machine's CPU (user, 2026-12-20, commit `2ed9096`, report `20261220-105109-cpu.json`, right after re-running the migration), against the ColBERT report `20261209-151806-cpu.json`: hit@1 0.333 (±0), hit@5 0.467 (−0.267), hit@10 0.600 (−0.133), MRR@10 0.415 (−0.071), p50 92 ms. de hit@10 0.857, en 0.286. Lost from the top 10: `example-fairphone-battery`, `example-offer-stairs`. `mieterhoehung` is back, but `offer-stairs`, found in every earlier dense-sparse run, is now missing, so hit@10 stays below the 0.667 of the experiment (criterion open). Suspected cause: the re-run migration rewrote all points and the approximate HNSW search returns slightly different neighbours; to be checked by re-running `scripts.eval_variants --only "(current)"` on the same index.
- `scripts.eval_variants` on the same index (user, 2026-12-20, commit `2ed9096`) gave identical numbers for `current+dedup` (0.333 / 0.467 / 0.600 / 0.415), so the route matches the experiment, and the index is the cause: `offer-stairs` dropped out without dedup too (hit@10 0.533). A second run (commit `cf54f05`) with two new variants that bypass the approximate dense search:

  | Variant | hit@1 | hit@5 | hit@10 | MRR | p50 |
  |---|---|---|---|---|---|
  | current | 0.400 | 0.467 | 0.533 | 0.441 | 10 ms |
  | current exact | 0.400 | 0.467 | 0.600 | 0.449 | 12 ms |
  | current, `hnsw_ef` 512 | 0.333 | 0.467 | 0.600 | 0.416 | 12 ms |
  | current + dedup | 0.400 | 0.467 | 0.600 | 0.449 | 11 ms |
  | current exact + dedup | 0.333 | 0.467 | 0.667 | 0.423 | 11 ms |
  | current, `hnsw_ef` 512 + dedup | 0.333 | 0.467 | 0.667 | 0.424 | 6 ms |

  Both recover `offer-stairs`. hit@1 of `current` changed between two runs on the same data (0.267 → 0.400), so the approximate search is not even stable between runs, probably because Qdrant was still optimizing segments after the re-migration.
- Chosen: exact dense search (`DENSE_SEARCH_PARAMS` in `qdrant_store_dense_sparse.py`: `exact=True`, quantization ignored). Same quality as `hnsw_ef` 512, about the same latency at 85k chunks, and evals become reproducible. Its cost grows linearly with the number of chunks (a full scan of 85k × 1024 floats per query); `hnsw_ef` is the fallback if the collection grows by an order of magnitude. Sparse search in Qdrant is always exact.
- `tests/test_vector_store.py`: a test checks that the dense prefetch is sent with `exact=True` and quantization ignored (the in-memory client searches exactly anyway, so the request is checked). Verified non-vacuous: fails without the store change. `run_tests.sh unit` 317 passed.
- Final eval (user, 2026-12-20, commit `87da499`, report `20261220-105852-cpu.json`, CPU only, exact dense search + dedup) against the ColBERT report `20261209-151806-cpu.json`:

  | | ColBERT | dense + sparse, exact + dedup | diff |
  |---|---|---|---|
  | hit@1 | 0.333 | 0.267 | −0.067 |
  | hit@5 | 0.733 | 0.467 | −0.267 |
  | hit@10 | 0.733 | 0.667 | −0.067 |
  | MRR@10 | 0.486 | 0.391 | −0.094 |
  | p50 (incl. query embedding) | 82 ms | 93 ms | +11 ms |

  de hit@10 1.000 (MRR 0.481), en 0.286 (MRR 0.214). Only `example-fairphone-battery` is lost from the top 10. hit@1 and MRR are a little below the experiment's `exact+dedup` row (0.333, 0.423): one query's first hit sits one rank lower in the full search path, which embeds the query separately; with 15 queries that is within noise. hit@10 meets the criterion.

## Follow-ups
- The server image's `torchvision` does not match its `torch` (`operator torchvision::nms does not exist`), so importing `sentence_transformers` fails: the `sentence-transformer:` embedding models and any `sentence_transformers` cross-encoder are broken in the image. Pin matching versions or drop `torchvision`.
- `qdrant-client` 1.20 in the image talks to Qdrant server 1.16.3 and warns that the versions are incompatible (more than one minor version apart). Pin the client or upgrade the server.
- `eval_search` reports `model_load_ms` close to 0 since NO-TICKET.shared-embedding-model: importing the search route already builds the shared provider before the timer starts. Time the first build instead, or drop the field.
- `chunks1` (9.9 GB) on the GPU machine is left over from `clean_qdrant.py`; delete it together with `chunks` once the decision is confirmed on the Ryzen.
- `server/scripts/clean_qdrant.py` is an unused one-off ColBERT compaction script (option C of the decision, rejected); remove it.
- `GET /database/export-vector-store` is broken for every Qdrant store: the hybrid store calls `client.export_collection`, which `qdrant-client` does not have, and the dense-sparse store does not implement export. Replace it with Qdrant snapshots, or remove it.

## Open questions
