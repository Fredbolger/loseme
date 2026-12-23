---
ticket: NO-TICKET
title: Leased embedding queue with claim and results API
status: archived
scope: python
decision: NO-TICKET.three-tier-split
affects: [develop/specs/embedding-queue.md, develop/specs/indexing-runs.md]
supersedes: []
created: 2026-12-20
archived: 2026-12-20
---

# Leased embedding queue with claim and results API

## Motivation
NO-TICKET.three-tier-split chose option A: a worker on the occasionally
running GPU machine fetches batches of waiting document parts from the
server, chunks and embeds them, and sends chunks and vectors back. This
change is the server side of that protocol, the first of the decision's four
changes. The worker (NO-TICKET.gpu-embedding-worker) and the server without
document embedding (NO-TICKET.cpu-query-server) build on it.

Today one loop inside the server takes queue rows with a plain `SELECT`, so
two loops on the same run can process the same row (legacy T1.3; the
regression tests in `tests/test_queue.py` fail on purpose). Leases fix that
and are what lets a worker that is switched off mid-batch lose nothing.

The storage decision (NO-TICKET.vector-storage-size) removed ColBERT from
the default BGE-M3 mode, so a part's vectors are a few kB per chunk and fit
an ordinary JSON request.

## Scope
In scope:
- Lease state for queue rows: a part is pending, leased (with a token and an
  expiry) or failed. Claiming is atomic, so a part is handed out once.
- Expired leases return to pending; a part whose lease expired three times
  is marked failed and no longer handed out.
- `POST /embedding/claim`: lease a batch of pending parts, after the
  server's skip check, with the claimant's embedding model and chunker
  checked against the server's.
- `POST /embedding/results`: store the chunks and vectors of leased parts,
  with the same checks as the current ingestion (old chunks replaced, part
  marked processed, indexed count raised).
- The server's own indexing loop claims parts through the same leases, so
  it and a worker can run side by side.
- A run completes when discovery has stopped and none of its parts is
  pending or leased, whether the last part was embedded by the server's loop
  or submitted by a worker.
- A run started with forced re-processing keeps that flag, so the skip check
  at claim time honours it.

Out of scope:
- The worker itself (NO-TICKET.gpu-embedding-worker).
- Stopping the server from embedding documents, and dropping its GPU
  requirement (NO-TICKET.cpu-query-server).
- Showing pending, leased and failed counts in the API and clients
  (NO-TICKET.pending-embedding-status).
- Retrying failed parts; they stay in the queue, marked failed, until the
  next scan of their source queues them again.
- Heartbeats to extend a lease: the claimant chooses the lease length.
- The other queue and run bugs (T1.4 `clear_queue`, T1.5 shared rescan run
  id, T1.6 blocking call in the rescan route, T4.3 busy-poll loop).

## Delta

### develop/specs/embedding-queue.md (NEW SPEC)

#### Purpose
How document parts waiting for chunking and embedding are handed out to the
server's own indexing loop and to embedding workers, and how their results
come back.

#### ADDED

##### QUEUE-001: Parts are leased to one claimant at a time
A claimant asks for up to `limit` parts (1–256) for a lease of
`lease_seconds` (30–3600). The server hands out the oldest pending parts of
runs that are running and not asked to stop, each with a lease token and the
time the lease expires, and with everything needed to chunk it (text,
metadata, locators, extractor). A leased part is not handed out again while
its lease lasts. Two claims that arrive at the same moment never receive the
same part. The server's own indexing loop claims parts the same way.
**Rationale:** a worker switched off mid-batch must lose nothing, and two
claimants must never embed the same part (legacy T1.3).

**Scenarios:**
- Given a running run with pending parts P1 and P2, queued in that order
  When a claim asks for 1 part
  Then it receives P1 with a lease token and expiry
  And a second claim receives P2, and a third receives nothing.
- Given one pending part
  When two claims arrive concurrently
  Then exactly one of them receives the part.
- Given a run that was asked to stop, with pending parts
  When a claim arrives
  Then it receives none of that run's parts.

##### QUEUE-002: Expired leases return to pending
A part whose lease has expired without a result is pending again and is
handed to the next claim with a new token. After its third expired lease a
part is marked failed instead and is no longer handed out.
**Rationale:** a crashed or switched-off worker releases its batch; a part
that crashes every worker must not block the queue forever.

**Scenarios:**
- Given part P leased with a lease of 30 seconds
  When 31 seconds pass without a result and a claim arrives
  Then the claim receives P with a new token.
- Given part P whose lease has expired three times
  When a claim arrives
  Then P is not handed out and is marked failed.

##### QUEUE-003: Embedding model and chunker must match
A claim and a result submission name the claimant's embedding model and its
chunker name and version. If any of them differs from the server's
configuration, the server refuses the request with HTTP 409, names its own
model and chunker, and leases or stores nothing.
**Rationale:** search embeds queries with the server's model; vectors of
another model or chunks of another chunker would silently corrupt results.

**Scenarios:**
- Given the server uses model `bge-m3` and chunker `simple` version `1.0`
  When a claim names model `nomic`
  Then the server answers 409 with `bge-m3`, `simple`, `1.0`, and no part is leased.

##### QUEUE-004: Unchanged parts are not handed out
Before leasing a part, the server applies the skip check of ingestion: a
part already indexed with the same checksum and extractor name and version
is marked processed in its run, counted as indexed and removed from the
queue without being handed out. In a run started with forced re-processing
every part is handed out.
**Rationale:** the GPU machine should only spend time on parts that need it.

**Scenarios:**
- Given part P already indexed with checksum `c1`, and queued again with checksum `c1`
  When a claim arrives
  Then P is not handed out, the run's indexed count rises by 1, and P leaves the queue.
- Given the same P in a run started with forced re-processing
  When a claim arrives
  Then P is handed out.

##### QUEUE-005: Submitting results
A claimant submits, per leased part, its lease token and the part's chunks,
each with its text, index and locator and the vectors the configured storage
mode needs (dense and sparse for `qdrant-dense-sparse`; also per-token
vectors for `qdrant-hybrid`; dense for `qdrant`). The server accepts a part
as long as its token is still the part's current token, also after the
lease expired if no one has claimed the part since. For an accepted part it
removes the part's previous chunks, stores the new chunks and vectors, marks
the part processed in its run with the new chunk IDs, raises the run's
indexed count and removes the part from the queue. A part with zero chunks
is accepted. A part whose token is not current, or whose vectors miss what
the storage mode needs or have the wrong dense size, is refused and nothing
of it is stored; the response lists accepted and refused parts with a
reason.
**Rationale:** a late result from a worker that lost its lease must not
overwrite the work of the worker that holds it now.

**Scenarios:**
- Given part P leased with token T and previously indexed with chunks C1, C2
  When a result for P with token T and chunks D1, D2, D3 is submitted
  Then the vector store holds D1–D3 and not C1, C2, P is marked processed with D1–D3, and P leaves the queue.
- Given P re-leased with token T2 after its lease T1 expired
  When a result with T1 is submitted
  Then it is refused as stale and nothing is stored.
- Given the mode `qdrant-dense-sparse`
  When a result for P has chunks without sparse vectors
  Then P is refused and stays leased.

### develop/specs/indexing-runs.md

#### ADDED

##### RUNS-002: A run completes when all its parts are done
A run completes once discovery has stopped and none of its parts is pending
or leased; failed parts do not hold it open. Completion is checked whenever
a part is processed, whoever processed it, and when discovery stops. On
completion the run removes the chunks of documents that were not seen again
in its scope, as before.
**Rationale:** with a worker the last part may be embedded long after
discovery ended, and not by the server's loop.

**Scenarios:**
- Given a run whose discovery has stopped, with one part leased to a worker and none pending
  When the server's loop finds nothing to claim
  Then the run stays running.
- Given the same run
  When the worker's result for that part is accepted
  Then the run is completed.
- Given a run with no queued parts left
  When its discovery stops
  Then the run is completed.

## Design
Follows NO-TICKET.three-tier-split ("Resulting changes": embedding-leases).

- **Queue schema** (metadata DB migration 014): `document_parts_queue` gets
  `lease_token` (NULL when pending), `lease_expires_at`, `lease_count`
  (number of leases handed out) and `state` (`pending`, `leased`, `failed`).
  `indexing_runs` gets `force_reprocess` (0/1), set by
  `POST /runs/start_indexing/{run_id}?force_reprocess=…`.
- **Atomic claim**: one write transaction (`BEGIN IMMEDIATE`) selects the
  oldest rows that are pending, or leased with an expired lease, of runs with
  status `running` and `stop_requested = 0`; rows whose `lease_count` is
  already 3 and whose lease expired become `failed`; the others get a new
  `uuid4` token, the expiry and `lease_count + 1`. SQLite serializes write
  transactions, so concurrent claims cannot take the same row. The skip
  check runs inside the claim for each candidate; skipped rows are
  completed and deleted, and the claim takes further rows until `limit` is
  reached or none are left.
- **Queue functions**: `claim_document_parts(limit, lease_seconds, holder)`,
  `get_leased_part(document_part_id, token)`, `complete_leased_part(...)`.
  `get_next_document_part_from_queue(run_id)` becomes a claim of one part of
  that run with the loop's lease (default 600 s), so the regression tests of
  T1.3 pass.
- **Routes**: a new router `server/api/app/routes/embedding.py` with
  `POST /embedding/claim` and `POST /embedding/results`, behind the API-key
  middleware like every non-exempt route. Request and response models:

  ```
  POST /embedding/claim
    {"model": "bge-m3", "chunker": {"name": "simple", "version": "1.0"},
     "limit": 16, "lease_seconds": 600}
  → 200 {"parts": [{"document_part_id", "lease_token", "lease_expires_at",
          "run_id", "text", "checksum", "source_type", "source_instance_id",
          "device_id", "source_path", "unit_locator", "content_type",
          "extractor_name", "extractor_version", "metadata_json",
          "created_at", "updated_at", "scope_json"}]}
  → 409 {"detail": ..., "server": {"model": ..., "chunker": {...}}}

  POST /embedding/results
    {"model": ..., "chunker": {...},
     "parts": [{"document_part_id", "lease_token",
                "chunks": [{"id", "text", "index", "unit_locator", "metadata",
                            "dense": [...], "sparse": {"<token id>": weight},
                            "colbert": [[...]] | null}]}]}
  → 200 {"accepted": ["..."], "refused": [{"document_part_id", "reason"}]}
  ```
  The model name is the `LOSEME_EMBEDDING_MODEL` value; the chunker is the
  server's `build_chunker()` name and version.
- **Storing results**: the part's row from `document_parts` (written by the
  skip check's upsert or by the claim) and the store's `remove_chunks`/`add`
  are reused from `ingest_document_part`, which is split so the in-process
  loop and the results route share "replace chunks, mark processed, count,
  dequeue, check completion".
- **Completion**: a function `complete_run_if_done(run_id)` (discovery
  stopped and no pending or leased rows → `cleanup_run`), called after each
  processed part, by the results route and by `POST
  /runs/discovering_stopped/{run_id}`. The loop exits when the run is
  complete or stopped, and otherwise waits while parts are leased elsewhere.

Alternatives considered:
- A separate lease table: the queue row is the unit of work, so its state
  belongs on it, and one table keeps the claim a single statement set.
- Heartbeats instead of a claimant-chosen lease length: more API and state;
  a batch of 16 parts takes well under a minute on the GPU.
- Skipping unchanged parts in the worker: the worker has no database, and
  the check needs `document_parts`.

## Milestones

### M1: Leases in the queue (Status: ✅ DONE)
Schema, atomic claim, expiry and the failed state; the in-process loop and
run completion use them. No new routes yet.

**Acceptance Criteria:**
- [x] Two consecutive claims of one pending part return it once, and two concurrent claims return it to exactly one claimant (QUEUE-001); the T1.3 tests in `tests/test_queue.py` pass, plus new tests in `tests/test_embedding_leases.py`
- [x] A claim hands out the oldest pending parts first, at most `limit`, and none of runs that are asked to stop (QUEUE-001); covered by a test
- [x] A part whose lease expired is handed out again with a new token; after three expired leases it is marked failed and not handed out (QUEUE-002); covered by tests with a controllable clock
- [x] A run with discovery stopped and one leased part stays running; it completes once that part is processed, and a run without queued parts completes when discovery stops (RUNS-002); covered by tests
- [x] Migration 014 adds the new columns to an existing metadata database with queued rows, which become pending; covered by a test

**Implementation Details:**
- `server/storage/metadata_db/migrations/014_queue_leases.py`: `state`, `lease_token`, `lease_expires_at`, `lease_count` on the queue (index on `state, created_at`), `force_reprocess` on runs (used from M2). Idempotent.
- `server/storage/metadata_db/document_parts_queue.py`:
  - `claim_document_parts(limit, lease_seconds, now=None)`: the claim for workers, limited to runs with status `running` and no stop request.
  - `get_next_document_part_from_queue(run_id, ...)`: the loop's claim of one part of its run, with a 600 s lease.
  - `count_open_parts(run_id)` counts pending and leased parts.
  - `remove_document_part_from_queue` takes an optional lease token and then deletes only the row still holding it.
  - Deviation from the Design: each claim is a single `UPDATE … WHERE id IN (SELECT … LIMIT n) RETURNING *` instead of a `BEGIN IMMEDIATE` transaction. SQLite runs one statement under its write lock, so it is just as atomic, and it works through the module's `fetch_all` helper. Each row gets its own token from `randomblob(16)`.
  - Exhausted leases are marked failed lazily, at the start of each claim. Timestamps are UTC strings in one fixed format, so they compare as text.
  - The `claim` holder name from the Design was not needed: the token identifies the lease.
- `server/api/app/run_completion.py` (new): `cleanup_run`, moved from `routes/runs.py` without changes, plus `run_is_done` and `complete_run_if_done`. The module has no model imports, so the results route (M3) can use it, and tests need no models.
- `routes/runs.py`:
  - `POST /runs/discovering_stopped/{run_id}` now calls `complete_run_if_done`.
  - The loop completes the run only when `run_is_done`. It waits 1 s per round while parts are leased elsewhere, and stops if the run was completed by someone else.
  - The loop removes a processed part only while it still holds the part's lease.
- Tests:
  - `tests/test_embedding_leases.py`, 13 tests in the unit list:
    - claim order, limit and distinct tokens;
    - 8 concurrent claims against one part, each with its own connection;
    - stopped and not-running runs are skipped;
    - the loop's claim skips parts leased elsewhere;
    - expiry and the failed state, with an explicit clock;
    - run completion, including the loop waiting for a worker-held part (with `time.sleep` patched);
    - migration 014 on an old schema.

    Verified non-vacuous: without the queue and loop changes, 11 of the 13 fail. The other two pass anyway: the migration test, because the migration file stayed, and "pending parts keep the run open".
  - `tests/test_queue.py`: the two T1.3 tests now pass. Their test hygiene was fixed:
    - they restore the patched `fetch_all` too;
    - the shared in-memory fixture in `tests/conftest.py` allows use from the test's threads (`check_same_thread=False`) and has the new columns.

    The T1.4 and T1.5 tests still fail on purpose; they are out of scope.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 330 passed. Full suite 416 passed, 17 failed, 1 collection error. Before this change there were 19 failures; the two fewer are the T1.3 tests, and the other failures are the same as before.

### M2: Claim API (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `POST /embedding/claim` returns up to `limit` parts with token, expiry and all fields needed for chunking (QUEUE-001); covered by a test in `tests/test_embedding_leases.py` through FastAPI's test client
- [x] A claim with a different model or chunker name or version is answered 409 with the server's values, and no part is leased (QUEUE-003); covered by a test
- [x] An unchanged, already indexed part is not handed out, counts as indexed and leaves the queue; in a run started with forced re-processing it is handed out (QUEUE-004); covered by tests
- [x] Without the API key the claim is answered 401; covered by a test

**Implementation Details:**
- `server/api/app/routes/embedding.py` (new router, registered in `routes/__init__.py` and `main.py`):
  - `POST /embedding/claim`. `limit` 1–256 (default 16) and `lease_seconds` 30–3600 (default 600) are validated by the request model (422 outside).
  - Parts are returned with the fields of the Design; `scope_json` is parsed into an object.
  - `server_identity()` gives the model (`LOSEME_EMBEDDING_MODEL`) and the name and version of `build_chunker()`. It is cached, because building the semantic chunker loads the model.
  - `identity_mismatch()` builds the 409 and will be reused by the results route (M3).
- Skip check (QUEUE-004):
  - `is_unchanged()` repeats the ingestion rule (same checksum, extractor name and version; the chunker is not compared, as the loop calls ingestion with `ignore_chunker_mismatch=True`). `ingest_document_part` itself is unchanged; M3 shares more of it.
  - Unchanged parts of non-forced runs are marked processed, counted, dequeued with their lease token, and the run is checked for completion (RUNS-002). The claim then takes further parts until `limit` is reached.
- `indexing_runs.set_force_reprocess` / `get_force_reprocess`; `POST /runs/start_indexing/{run_id}` stores the flag (column from migration 014). Paperless scans go through the same function. `POST /runs/resume/{run_id}` keeps the stored flag; its loop still runs without force, as before.
- Tests: 11 new in `tests/test_embedding_leases.py`, using the full app with the model builders patched:
  - fields and order;
  - the bounds of `limit` and `lease_seconds`;
  - three kinds of mismatch;
  - skip, changed part, forced run;
  - `start_indexing` stores the flag;
  - skipping the last part completes the run;
  - 401 without the key.

  Verified non-vacuous: with the identity check and the skip check disabled, 5 tests fail (the 3 mismatch tests and 2 skip tests).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 341 passed. Full suite 427 passed, 17 failed, 1 collection error; the failures are the same as after M1.

### M3: Results API (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] A result with a current token replaces the part's previous chunks in the vector store, marks the part processed with the new chunk IDs, raises the indexed count and dequeues it (QUEUE-005); covered by a test against an in-memory vector store
- [x] A result with a stale token is refused and stores nothing; a result after expiry but before any new claim is accepted (QUEUE-005); covered by tests
- [x] Under `qdrant-dense-sparse`, chunks without sparse vectors or with a dense size other than 1024 are refused per part, and the part stays leased (QUEUE-005); covered by a test
- [x] A result with a different model or chunker is answered 409 and stores nothing (QUEUE-003); covered by a test
- [x] The accepted result for the last part of a run whose discovery has stopped completes the run (RUNS-002); covered by a test

**Implementation Details:**
- `server/api/app/routes/embedding.py`: `POST /embedding/results`.
  - Request models `ResultsRequest` (at most 256 parts), `PartResult` and `ResultChunk`, as in the Design. Sparse keys arrive as digit strings and are read as token IDs.
  - The model and chunker are checked first (409, reusing `identity_mismatch`).
  - Then each part on its own:
    - the token must be current;
    - every chunk's vectors must fit the storage mode (`vector_requirements()`: dense size, plus sparse for `qdrant-dense-sparse` and `qdrant-hybrid`, plus per-token vectors for `qdrant-hybrid`).
  - A refused part is listed with its reason ("stale lease token", "chunk D1: sparse vector missing", ...). Nothing of it is stored and it stays leased.
  - An error while storing is also reported per part ("storage error: ..."); the part stays leased, so the worker can resend it.
  - Chunks get their source type, path, device and part ID from the queued part, not from the worker.
- `document_parts_queue.get_leased_part(document_part_id, lease_token)`: the queue row whose lease still has this token, whether or not it expired. A part that became failed has no token any more, so a late result for it is stale.
- `server/api/app/part_storage.py` (new): `replace_part_chunks` removes the old chunks, records the part, adds the new chunks (3 attempts each), marks the part processed with the new chunk IDs, raises the indexed count and clears the distribution cache. The results route and `ingest_document_part` both use it.
  - In ingestion, chunking and embedding now come before the old chunks are removed, so a failing embedding leaves the old chunks in place.
- Bug fixed on the way: `document_parts.chunk_ids` is a JSON string, and ingestion passed it unparsed to `remove_chunks`. The Qdrant stores turned each character into a point ID, so **the old chunks of a re-indexed part were never deleted** (the in-memory store hid it by matching substrings). `replace_part_chunks` parses the list; the test checks the exact IDs passed. Chunks orphaned before this fix stay in Qdrant (see Follow-ups).
- Known gap: between the token check and the dequeue, the lease can expire and be claimed again. Both results are then stored; the later one wins and the earlier one only fails to dequeue. Chunk IDs come from the chunker, so this needs a lease that ran out mid-request.
- Tests: 11 new in `tests/test_embedding_leases.py` (`TestResultsRoute`):
  - replacing chunks;
  - zero chunks;
  - stale token, then the current one;
  - accepted after expiry;
  - three incomplete-vector cases under `qdrant-dense-sparse`;
  - two mismatches;
  - completing the run;
  - 401 without the key.

  Verified non-vacuous: disabling the stale-token check, the vector check, the chunk ID parsing, the identity check or the completion call each makes its tests fail (1, 3, 1, 2 and 1 tests).
- `test_loop_waits_for_leased_part_then_completes` (M1) now leases by the real clock. With a lease from the fixed test time it began to fail once the real clock passed that time plus 10 minutes, because the loop claims by the real clock.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 352 passed. Full suite 438 passed, 17 failed, 1 collection error; the failures are the same as before.

### M4: Indexing still works on the GPU machine (Status: ✅ DONE)
No worker exists yet, so the server's own loop does all the work, now through
leases.

**Acceptance Criteria:**
- [x] A scan of a filesystem source on the GPU machine completes, and its new documents are found by search (manual) — user, 2026-12-20
- [x] A forced rescan of a small source completes, and the run's indexed count equals its discovered count (manual) — user, 2026-12-20: a forced rescan of a filesystem source indexed as many documents as it discovered
- [x] A claim with `curl` against the running server, with a wrong model name, is answered 409 with the server's model and chunker (manual) — user, 2026-12-20: answered with `bge-m3`, chunker `semantic` 1.0

**Implementation Details:**
- No code: manual checks on the GPU machine with M3 deployed (commit `706d562`), by the user on 2026-12-20.
- The scan with new documents was confirmed by the user later on 2026-12-20, once search worked in the browser again (NO-TICKET.client-ids-over-http).

## Follow-ups
- The queue keeps rows of deleted runs: on the GPU machine about 5,230 of 5,553 queued rows (with their full text) belonged to runs that no longer exist, plus one row of the old shared `reindexing_run` (T1.5). They are never handed out, but they take up space. Delete queue rows with a run deletion, and clean up existing orphans once.
- Orphaned chunks: until M3, re-indexing a changed part never deleted its old chunks from Qdrant (see M3). `server/api/app/audit_orphan_chunks.py` can find them; clean them up once on the GPU machine.
- `upsert_document_part` does not update `checksum` (nor `source_type`, `source_instance_id`, `device_id`, `created_at`) when the part exists. A part whose content changed keeps its first checksum, so the skip check sees it as changed and re-embeds it on every scan. Not changed here: the skip rule is out of scope.
- Web client: after "Scan" on the Sources tab, the "Re-index already processed documents?" dialog kept reappearing after a choice (user, 2026-12-20). Only one run per choice reached the server, so it is a UI issue; not reproduced yet.

## Open questions
- Lease defaults: 600 s for the server's loop, and for workers whatever they
  request within 30–3600 s. Batch limit 1–256. Fine?
- Failing after three expired leases: is three right, and should failed
  parts be retried automatically at the next scan (they are, since a scan
  queues them again) or only by hand?
