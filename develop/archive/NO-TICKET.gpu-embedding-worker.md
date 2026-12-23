---
ticket: NO-TICKET
title: GPU embedding worker
status: archived
scope: python
decision: NO-TICKET.three-tier-split
affects: [develop/specs/embedding-worker.md, develop/specs/embedding-queue.md]
supersedes: []
created: 2026-12-20
archived: 2026-12-20
---

# GPU embedding worker

## Motivation
NO-TICKET.three-tier-split chose a worker on the occasionally running GPU
machine that pulls leased batches from the server, chunks and embeds them,
and sends chunks and vectors back. NO-TICKET.embedding-leases built the
server side (QUEUE-001 to QUEUE-006). This change builds the worker: the
second of the decision's four changes. Once it exists, the server can stop
embedding documents itself (NO-TICKET.cpu-query-server).

One gap in the protocol shows up here: the BGE-M3 provider always returns
per-token (ColBERT) vectors. In the default storage mode `qdrant-dense-sparse`
the server does not store them, and in JSON they are several megabytes per
chunk. The worker must therefore know which vectors the server needs.

## Scope
In scope:
- A worker that, while running, claims batches, chunks and embeds each part
  with the configured chunker and model, and submits each part's result.
- Claims name the vectors the server's storage mode needs; the worker sends
  only those.
- Waiting when the queue is empty, retrying while the server is unreachable,
  and backing off when the server refuses its model or chunker.
- A container image and its own Compose file for the GPU machine, configured
  by environment variables only.

Out of scope:
- Stopping the server's own indexing loop and its GPU requirement
  (NO-TICKET.cpu-query-server). Until then the loop and the worker share the
  queue; leases keep them from embedding a part twice.
- Showing waiting parts in clients (NO-TICKET.pending-embedding-status).
- Embedding several chunks per model call (ROADMAP *Later*: "Batch chunks per
  embedding call at indexing time").
- Skipping the computation of per-token vectors in the provider; they are
  computed and dropped when not needed.
- Several workers at once, Wake-on-LAN, a CPU fallback (decision: WON'T and
  COULDs).

## Delta

### develop/specs/embedding-queue.md

#### ADDED

##### QUEUE-007: Claims name the vectors the server needs
Every successful claim response also names the vectors each chunk of a
result must carry in the server's storage mode: the dense size, and whether
sparse and per-token vectors are needed. It is the same rule the server
applies when it checks results (QUEUE-005), and it is part of the response
even when no part is handed out:

```
→ 200 {"parts": [...],
       "vectors": {"dense": 1024, "sparse": true, "colbert": false}}
```
**Rationale:** a worker needs no copy of the server's storage configuration,
and does not send per-token vectors the server would discard.

**Scenarios:**
- Given the storage mode `qdrant-dense-sparse`
  When a claim succeeds
  Then the response names `{"dense": 1024, "sparse": true, "colbert": false}`.
- Given the storage mode `qdrant-hybrid`
  When a claim succeeds with no part to hand out
  Then the response has no parts and names `"colbert": true`.

### develop/specs/embedding-worker.md (NEW SPEC)

#### Purpose
How the embedding worker on the GPU machine drains the server's queue of
parts waiting for chunking and embedding, using the protocol of
`develop/specs/embedding-queue.md`.

#### ADDED

##### WORKER-001: The worker drains the queue while it runs
While it runs, the worker claims batches of parts (`limit`, default 16, and
`lease_seconds`, default 600), chunks each part with its configured chunker,
embeds each chunk with its configured model, and submits the result of each
part as soon as that part is embedded. When a claim returns no parts it
waits (default 30 seconds) and claims again. It runs until it is stopped.
**Rationale:** switching the GPU machine on is all it takes to index the
backlog; a part is stored as soon as it is ready, so stopping the worker
mid-batch loses at most the part in progress, which returns to the queue
when its lease expires (QUEUE-002).

**Scenarios:**
- Given a running run with pending parts P1, P2 and P3, and a worker with batch size 2
  When the worker runs until the queue is empty
  Then all three parts are stored and leave the queue, and the worker keeps polling.
- Given a batch of P1 and P2 claimed by the worker
  When the worker is stopped after submitting P1
  Then P1 is stored and P2 stays leased until its lease expires.

##### WORKER-002: Worker results equal in-process indexing
For the same part, chunker and model, the worker produces the same chunks as
the server's own indexing: the same chunk IDs, texts, indexes and locators,
and the same vectors. It sends only the vectors the claim response names
(QUEUE-007).
**Rationale:** search must not depend on which of the two embedded a part,
and a part re-embedded by the other one replaces its chunks exactly.

**Scenarios:**
- Given part P and the `simple` chunker
  When the worker embeds P and the server ingests P in-process
  Then both store the same chunk IDs, texts and dense vectors.
- Given a claim response naming `"colbert": false`
  When the worker submits a part embedded with BGE-M3
  Then its chunks carry no per-token vectors.

##### WORKER-003: The worker survives an unavailable or refusing server
- While the server is unreachable or answers with a server error, the worker
  waits and retries, with waits growing up to 5 minutes; it does not exit.
- When the server refuses its model or chunker (409), the worker logs its own
  and the server's model and chunker, claims nothing for 5 minutes and then
  tries again.
- When chunking or embedding a part fails, the worker logs the error, does
  not submit that part and continues with the next one; the part returns to
  the queue when its lease expires and is eventually marked failed
  (QUEUE-002).
- Parts the server refuses are logged with their reason.

**Rationale:** the GPU machine is switched on and off independently of the
server; the worker must never need a manual restart, and one bad part must
not block the backlog.

**Scenarios:**
- Given the server is unreachable
  When the worker claims
  Then it logs the failure and retries later without exiting.
- Given the server uses chunker `semantic` 1.0 and the worker `simple` 1.0
  When the worker claims
  Then it logs both chunkers and claims again only after 5 minutes.
- Given a batch of P1 and P2 where embedding P1 raises an error
  When the worker processes the batch
  Then P2 is submitted and P1 is not.

##### WORKER-004: The worker holds no state
The worker is configured by environment variables only: the server's URL and
API key, the embedding model, the chunker, whether to use CUDA, the batch
size, the lease length and the polling interval. Besides the downloaded model
files it stores nothing, and it never accesses the server's databases.
**Rationale:** the GPU machine can be reinstalled or switched off at any time
without losing anything (decision: stateless SHOULD).

**Scenarios:**
- Given a worker container that is removed and created again with the same configuration
  When it starts
  Then it resumes draining the queue without any other setup.

## Design
Follows NO-TICKET.three-tier-split ("Resulting changes":
gpu-embedding-worker).

- **Server (QUEUE-007)**: the claim route adds `vector_requirements()`
  (already used by the results route) to its response. The 409 and 422
  responses stay unchanged.
- **Code**: a package `server/worker/` next to `server/pipeline/`, so the
  worker reuses `wiring.build_chunker()` and `build_embedding_provider()`,
  and with them the exact chunkers and providers of in-process ingestion
  (WORKER-002). Entry point `python -m worker`.
  - `worker/config.py`: `LOSEME_API_URL`, `LOSEME_API_KEY` (the client's
    variable names), the existing `LOSEME_EMBEDDING_MODEL`, `LOSEME_CHUNKER`,
    `LOSEME_USE_CUDA`, plus `LOSEME_WORKER_BATCH_SIZE` (16),
    `LOSEME_WORKER_LEASE_SECONDS` (600), `LOSEME_WORKER_POLL_SECONDS` (30).
  - `worker/client.py`: the two calls of QUEUE-006 over `httpx` (already a
    server dependency), with the `X-API-Key` header. The client takes an
    `httpx.Client`, so tests can pass FastAPI's test client of the real app.
  - `worker/loop.py`: `run_once()` claims one batch and processes it; `run()`
    repeats it with the waits of WORKER-001 and WORKER-003. Sleeping goes
    through an injectable function so tests need no real waits.
  - Per part: build a `DocumentPart` from the claimed fields, `chunk()`, one
    `embed_document()` per chunk (as ingestion does), drop the vectors the
    claim did not ask for, convert numpy arrays to lists, submit.
  - The model name and the chunker name and version sent with each request
    are `LOSEME_EMBEDDING_MODEL` and the built chunker's `name` and `version`,
    as the server computes its own (`server_identity()`).
- **Image**: `server/Dockerfile.worker`, the server's base and dependency
  layers (CUDA build of torch, `FlagEmbedding`), but only `core`,
  `pipeline/`, `wiring.py` and `worker/` copied; no API, storage or preview
  code. `wiring.py` imports its chunkers, providers and stores only inside
  the functions, so it works without the storage code.
- **Compose**: `docker-compose.worker.yml` with one service `worker`
  (`runtime: nvidia`, GPU reservation, `hf_cache` volume for the model files,
  `restart: unless-stopped`, `env_file: .env.worker`), and a committed
  `.env.worker.example`. README gets a section "GPU embedding worker".
- Until NO-TICKET.cpu-query-server, a scan also starts the server's own
  loop, so both embed parts of the same run. Each logs what it embedded,
  which is how the manual check tells them apart.

Alternatives considered:
- The worker copies the server's storage mode (`LOSEME_VECTOR_STORAGE`) to
  decide what to send: a second place to keep in sync; a mismatch would
  either waste bandwidth or have every part refused.
- One results request per batch: smaller overhead, but stopping the worker
  loses the whole batch until the lease expires, and requests grow with the
  batch.
- Reusing the server image with another command: simplest, but ships the
  whole API and storage code to the GPU machine; the slim image is a few
  `COPY` lines more.
- A separate top-level `worker/` project with its own copy of the chunkers:
  two copies would drift and break WORKER-002.

## Milestones

### M1: Claims name the needed vectors (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] A successful claim names the dense size and whether sparse and per-token vectors are needed, also when no part is handed out, for `qdrant-dense-sparse` and `qdrant-hybrid` (QUEUE-007); covered by tests in `tests/test_embedding_leases.py`

**Implementation Details:**
- `server/api/app/routes/embedding.py`: the claim response gets `"vectors": vector_requirements()`, the function the results route already checks against. The 409 and 422 responses are unchanged.
- Under `qdrant` and `qdrant-hybrid` the dense size comes from the embedding provider, which the server has loaded anyway; under `qdrant-dense-sparse` it is the constant 1024.
- Tests: 2 new in `tests/test_embedding_leases.py`: dense-sparse with a part handed out, and hybrid without parts (dense size 8 from the test's dummy provider). Both failed before the change (`KeyError: 'vectors'`).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 354 passed. Full suite 440 passed, 17 failed, 1 collection error; the failures are the same as before.

### M2: Worker loop (Status: ✅ DONE)
The worker as a library and `python -m worker`, tested against the real app
through FastAPI's test client, with the dummy embedding provider and the
`simple` chunker.

**Acceptance Criteria:**
- [x] Against the real app, the worker drains a run with three pending parts in batches of 2: all parts are stored, leave the queue, and the run completes once its discovery has stopped (WORKER-001); covered by a test in `tests/test_embedding_worker.py`
- [x] A part embedded by the worker and the same part ingested in-process store the same chunk IDs, texts, indexes, locators and dense vectors (WORKER-002); covered by a test
- [x] With a claim response naming `"colbert": false`, submitted chunks carry no per-token vectors even if the provider returns them (WORKER-002); covered by a test
- [x] A part is submitted before the next part of the batch is chunked, so stopping after the first part leaves the second leased and the first stored (WORKER-001); covered by a test
- [x] Unreachable server and server errors lead to growing waits up to 5 minutes without exiting; a 409 logs both identities and waits 5 minutes; a part whose embedding fails is not submitted while the next one is; refused parts are logged with their reason (WORKER-003); covered by tests with a fake transport and a recorded sleep
- [x] The worker reads its configuration from the environment variables of the Design, with the stated defaults (WORKER-004); covered by a test

**Implementation Details:**
- `server/worker/` (new package, entry point `python -m worker [--once]`):
  - `config.py`: `WorkerConfig.from_env()` reads the variables of the Design; model, chunker and CUDA come from `loseme_core.config` as for the server.
  - `client.py`: `EmbeddingClient` over an `httpx.Client`. A 409 raises `IdentityRefused` with the server's identity. Connection errors and any other non-200 answer raise `ServerUnavailable` (also 401 and 422, which point to a configuration error; the log shows the status and body).
  - `loop.py`:
    - `Worker.embed_part` builds a `DocumentPart` from the claimed fields and makes one `embed_document` call per chunk, as ingestion does.
    - `to_result_chunk` keeps only the vectors the claim names (QUEUE-007) and turns numpy values into plain JSON values; sparse token IDs become strings.
    - `run_once` submits each part right after embedding it. `run` loops with the waits of WORKER-001 and WORKER-003: 5, 10, 20, … s up to 300 s while the server is unavailable, starting over after a successful claim; 300 s after a 409; the poll interval when a claim returns no parts.
  - `__main__.py` builds chunker and provider through `wiring` and identifies the worker as the server does (`LOSEME_EMBEDDING_MODEL`, chunker name and version).
- Deviation: a failure while submitting (server gone mid-batch) is treated like an unavailable server, so the rest of the batch is left to its leases. The spec did not say; this keeps the loop simple and loses nothing.
- Tests: `tests/test_embedding_worker.py`, 12 tests, in the unit list of `run_tests.sh`.
  - WORKER-001 and WORKER-002 run against the real app through FastAPI's test client, reusing the `api` fixture of `tests/test_embedding_leases.py`:
    - a run of three parts drained in batches of 2, then completed;
    - the order chunk p1 → submit p1, with the worker stopped after that: p1 stored, p2 still leased;
    - the same part through the worker and through `ingest_document_part` (with patched store, chunker and provider): identical chunk IDs, texts, indexes, locators, metadata and dense vectors.
  - Vector selection: a provider returning dense, sparse and per-token vectors as numpy values.
  - WORKER-003 uses `httpx.MockTransport` and a recording sleep: connection error, HTTP 500, start-over after success, 409 with both chunkers in the log, a failing part skipped, a refusal logged.
  - WORKER-004: defaults, values from the environment, API key header.
  - Verified non-vacuous by switching off one behavior at a time; each made its tests fail:
    - per-part submission;
    - same chunk metadata;
    - per-token vectors only when named;
    - growing waits;
    - waits starting over;
    - the 409 wait;
    - skipping a failing part;
    - logging refusals;
    - sending the API key;
    - the idle poll.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 366 passed. Full suite 452 passed, 17 failed, 1 collection error; the failures are the same as before.

### M3: Worker image and Compose file (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `docker compose -f docker-compose.worker.yml config` succeeds with `.env.worker.example` copied to `.env.worker` (WORKER-004); command output
- [x] The worker image contains no `api/`, `storage/` or `preview/` code, and `python -m worker --help` (or a start without a reachable server) runs in it without import errors (WORKER-004); checked by `docker build` and `docker run` on the GPU machine (manual) — user, 2026-12-20: `/app` holds `pipeline`, `requirements-worker.txt`, `wiring.py`, `worker`
- [x] README has a section "GPU embedding worker" with setup and configuration (WORKER-004); checked by reading it

**Implementation Details:**
- `server/Dockerfile.worker`: the server's base (`python:3.11-slim`, build tools, CUDA 12.1 build of torch), then only `core`, `server/pipeline/`, `server/wiring.py` and `server/worker/`; command `python -m worker`.
  - torch without torchvision and torchaudio: the chunkers and providers do not import them.
  - Dependencies come from a new `server/requirements-worker.txt`: what `pipeline/` imports, with the same versions as `server/requirements.txt` (no FastAPI, Qdrant client, pypdf, …).
- `docker-compose.worker.yml`:
  - Its own project name `loseme-worker`, so `up`/`down` from the same checkout never treat the server's containers as orphans.
  - `runtime: nvidia` with a GPU reservation, `restart: unless-stopped`.
  - `extra_hosts: host.docker.internal:host-gateway`, so a server on the same machine is reachable.
  - Volume `hf_cache` for the model files. It is the worker project's own volume, so the model is downloaded once more on a machine that also runs the server.
- `.env.worker.example` (committed; `.env.worker` is git-ignored like the other env files): BGE-M3 with the semantic chunker, as on the GPU machine.
- README: new section "3. GPU Embedding Worker (optional)" under Quick Start, with setup, behavior and the variables table; `server/worker/` in the project structure.
- Checks on the dev machine:
  - `docker compose -f docker-compose.worker.yml config` succeeds with the example copied to `.env.worker` (removed again afterwards).
  - A directory holding only what the image copies (`pipeline/`, `wiring.py`, `worker/`, plus core) imports all worker modules and builds the `simple` chunker without loading any `api`, `storage` or `preview` module; `python -m worker --help` works there.
  - The image itself is not built here (no GPU, and the CUDA build of torch is several GB).
- Manual criterion confirmed by the user on 2026-12-20 after building the image on the GPU machine. `/app` also holds `requirements-worker.txt`, which the Dockerfile copies there for `pip install`.

### M4: The worker indexes on the GPU machine (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] With the worker running on the GPU machine, a forced rescan of a small source completes, the worker's log shows parts it submitted, and those documents are found by search (WORKER-001, WORKER-002) (manual) — user, 2026-12-20
- [x] Stopping the worker container during a rescan and starting it again loses no part: the run completes and its indexed count equals its discovered count (WORKER-001, WORKER-004) (manual) — user, 2026-12-20
- [x] A worker started with a different chunker than the server logs both chunkers and keeps running without claiming (WORKER-003) (manual) — user, 2026-12-20

**Implementation Details:**
- No code: manual checks by the user on the GPU machine on 2026-12-20, with server and worker on this branch and the worker reaching the server through `host.docker.internal`.
- The first start downloaded BGE-M3 into the worker's own cache volume in about 4.5 minutes. The download shows no progress in `docker compose logs`, and the large files stay at 0 bytes until they are complete, so it looks stuck while it runs. The README mentions the download; the duration is now known.

## Follow-ups
- The worker logs one `httpx` INFO line per request, so an idle worker writes a line every 30 seconds. Lower the `httpx` logger to WARNING in `python -m worker`.
- On a machine that runs server and worker, the worker downloads the model a second time into its own volume (about 2.3 GB). An optional setting for an existing cache volume would avoid it.

## Open questions
- Defaults: batch size 16, lease 600 s, polling every 30 s, waits up to
  5 minutes. Fine?
- One result request per part (chosen) instead of per batch: fine?
- Until NO-TICKET.cpu-query-server, the server's own loop and the worker share
  every run. Acceptable for this change, or should the worker change already
  let the server's loop be switched off by a setting?
