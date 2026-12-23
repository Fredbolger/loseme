---
ticket: NO-TICKET
title: Server without document embedding and GPU
status: archived
scope: python
decision: NO-TICKET.three-tier-split
affects: [develop/specs/embedding-queue.md, develop/specs/indexing-runs.md, develop/specs/embedding-worker.md, develop/specs/search.md]
supersedes: []
created: 2026-12-20
archived: 2026-12-23
---

# Server without document embedding and GPU

## Motivation
NO-TICKET.three-tier-split moves document embedding to an occasionally
running GPU machine, so the always-on server can be the Ryzen without a GPU.
The worker exists now (NO-TICKET.gpu-embedding-worker), but the server still
starts its own indexing loop for every run, embeds documents with it, and
requires an NVIDIA GPU. This change is the third of the decision's four:
the server embeds only search queries, on its CPU, and no longer needs a
GPU.

Decided with the user on 2026-12-20:
- The server's own indexing loop is removed, not kept behind a setting. The
  decision's CPU-fallback COULD is served by running the worker container on
  the server against itself; there is one embedding pipeline.
- The server image and Compose file are CPU-only.
- Unchanged parts are skipped when they are queued, not only when a worker
  claims them, so a rescan of an unchanged source completes while the GPU
  machine is off.

## Scope
In scope:
- Removing the server's indexing loop and in-process ingestion: starting or
  resuming a run only marks it running.
- A stop request interrupts a running run at once (today the loop does it).
- The skip check of unchanged parts when a part is queued, for client scans
  and the server's own Paperless scans.
- Removing `POST /ingest/document_part` and `GET /queue/next/{run_id}`, which
  no client calls; the latter leases a part that nobody processes.
- A CPU-only server image (CPU build of PyTorch) and a Compose file without
  GPU.
- Search on the CPU with the same model, measured with the eval set.

Out of scope:
- Showing how many parts wait for embedding (NO-TICKET.pending-embedding-status).
- Moving the server to the Ryzen; the server keeps running on the GPU machine,
  now without using its GPU.
- A smaller embedding model for queries; the model stays the documents'.
- Retrying failed parts, Wake-on-LAN.

## Delta

### develop/specs/embedding-queue.md

#### MODIFIED

##### QUEUE-001: Parts are leased to one claimant at a time
**Before:**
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

**After:**
A claimant asks for up to `limit` parts (1–256) for a lease of
`lease_seconds` (30–3600). The server hands out the oldest pending parts of
runs that are running and not asked to stop, each with a lease token and the
time the lease expires, and with everything needed to chunk it (text,
metadata, locators, extractor). A leased part is not handed out again while
its lease lasts. Two claims that arrive at the same moment never receive the
same part. Claims are the only way parts leave the queue for embedding; the
server does not embed documents itself (RUNS-003).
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

##### QUEUE-004: Unchanged parts are not handed out
**Before:**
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

**After:**
The server applies a skip check when a part is queued and again before it
leases a part: a part already indexed with the same checksum and extractor
name and version is marked processed in its run and counted as discovered
and indexed. At queuing it does not enter the queue; at a claim it leaves
the queue without being handed out (it may have been indexed since it was
queued, e.g. by another run). In a run started with forced re-processing
every part is queued and handed out.
**Rationale:** the GPU machine should only spend time on parts that need it,
and a rescan of an unchanged source completes while it is off.

**Scenarios:**
- Given part P already indexed with checksum `c1`, and a running run without forced re-processing
  When P is queued again with checksum `c1`
  Then P does not enter the queue, and the run's discovered and indexed counts rise by 1.
- Given the same P in a run started with forced re-processing
  When P is queued
  Then P enters the queue and a claim hands it out.
- Given P queued with checksum `c1` while not yet indexed, and then indexed with `c1` by another run
  When a claim arrives
  Then P is not handed out, the run's indexed count rises by 1, and P leaves the queue.

### develop/specs/indexing-runs.md

#### ADDED

##### RUNS-003: The server does not embed documents
Starting or resuming a run marks it running and records whether it
re-processes unchanged parts; the server itself neither chunks nor embeds
its parts. Its pending parts wait for an embedding worker
(`develop/specs/embedding-worker.md`); while no worker runs, the run stays
running. A stop request marks a running run interrupted at once, and its
parts are not handed out until it is resumed.
**Rationale:** the always-on server has no GPU (NO-TICKET.three-tier-split);
documents are embedded only by workers, so there is one embedding pipeline.

**Scenarios:**
- Given a run with two changed parts queued and no worker running
  When its discovery stops
  Then the run stays running, both parts stay pending, and no chunks are stored.
- Given a running run with pending parts
  When a stop is requested
  Then the run is interrupted and a claim receives none of its parts
  And after it is resumed, a claim receives them.

#### MODIFIED

##### RUNS-002: A run completes when all its parts are done
**Before:**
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

**After:**
A run completes once discovery has stopped and none of its parts is pending
or leased; failed parts do not hold it open. Completion is checked whenever
a part is processed or skipped, and when discovery stops. On completion the
run removes the chunks of documents that were not seen again in its scope,
as before.
**Rationale:** the last part may be embedded by a worker long after
discovery ended.

**Scenarios:**
- Given a run with one part leased to a worker and none pending
  When its discovery stops
  Then the run stays running.
- Given the same run
  When the worker's result for that part is accepted
  Then the run is completed.
- Given a run with no queued parts left
  When its discovery stops
  Then the run is completed.

### develop/specs/embedding-worker.md

#### MODIFIED

##### WORKER-002: Worker results are reproducible
**Before:**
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

**After:**
For the same part, chunker and model, the worker always produces the same
chunks: the same chunk IDs (derived from the part, its checksum and the
chunk index), texts, indexes and locators, and the same vectors. It sends
only the vectors the claim response names (QUEUE-007).
**Rationale:** a part re-embedded by any worker replaces its chunks exactly,
and search does not depend on which worker embedded it.

**Scenarios:**
- Given part P and the `simple` chunker
  When two workers embed P one after the other
  Then both store the same chunk IDs, texts and dense vectors.
- Given a claim response naming `"colbert": false`
  When the worker submits a part embedded with BGE-M3
  Then its chunks carry no per-token vectors.

### develop/specs/search.md

#### ADDED

##### SEARCH-006: Search runs without a GPU
The server needs no GPU. It embeds each search query on its CPU with the
configured embedding model, the model the stored document vectors were made
with. With BGE-M3 and the storage mode `qdrant-dense-sparse`, the median
search over the evaluation set takes less than 1 second.
**Rationale:** the always-on server has no GPU; queries must be embedded
with the documents' model or the vectors do not match
(NO-TICKET.three-tier-split, NO-TICKET.vector-storage-size).

**Scenarios:**
- Given the server container started without a GPU, with BGE-M3 and `qdrant-dense-sparse`
  When the evaluation set is run against it
  Then hit@1/5/10 and MRR@10 equal those of the latest report, and the median latency is below 1 second.

## Design
Follows NO-TICKET.three-tier-split ("Resulting changes": cpu-query-server).

- **Runs** (`server/api/app/routes/runs.py`):
  - `run_indexing_process` is removed. `POST /runs/start_indexing/{run_id}`
    sets the resume flag, the force flag and the status `running`;
    `POST /runs/resume/{run_id}` the resume flag and `running`. Neither starts
    a background task. Paperless scans call the same function.
  - `POST /runs/request_stop/{run_id}` and `POST /runs/stop_latest/{type}`
    set the status `interrupted` together with the stop request (as the loop
    did when it saw the request). `stop_all` already does.
  - The module no longer imports `torch` or the ingest route.
- **Skip at queuing** (QUEUE-004): a function `queue_or_skip(part, run_id)`
  next to the claim's skip check in `server/api/app/routes/embedding.py`
  (or a small module both use): if the run is not forced and
  `is_unchanged(old_part, part)`, mark the part processed, raise the
  discovered and indexed counts and return `skipped`; otherwise queue it as
  today. `POST /queue/add` and the Paperless scan (`routes/paperless.py`) use
  it. Completion stays with `POST /runs/discovering_stopped` (RUNS-002).
- **Removed code**: `server/api/app/routes/ingest.py` (route and module; its
  shared part, `replace_part_chunks`, stays in `part_storage.py` for the
  results route), `GET /queue/next/{run_id}`, and
  `get_next_document_part_from_queue` with `LOOP_LEASE_SECONDS`.
- **Image and Compose**: `server/Dockerfile` installs `torch` alone from the
  PyTorch CPU index (`https://download.pytorch.org/whl/cpu`), without
  `torchvision` and `torchaudio`, which nothing imports; this probably also
  resolves the *Later* entry "Server image: torchvision does not match
  torch". `docker-compose.server.yml` loses `runtime: nvidia`, the GPU
  reservation and the `NVIDIA_*` variables; `.env.server.example` sets
  `LOSEME_USE_CUDA=false`. `run_completion._empty_cuda_cache` stays harmless
  and is removed with the torch import.
- **Tests**: tests of removed code are moved, not dropped:
  - the two T1.3 race tests in `tests/test_queue.py` call
    `claim_document_parts` instead of the removed function;
  - `tests/test_ingest_skip_logic.py` and the ingest tests of
    `tests/test_api_integration.py` become tests of the skip at queuing
    through `POST /queue/add`;
  - the loop tests in `tests/test_embedding_leases.py` (`runs_route`) are
    replaced by RUNS-002/RUNS-003 tests without a loop;
  - the in-process comparison in `tests/test_embedding_worker.py` compares
    two worker runs;
  - search tests that fed documents through `/ingest/document_part` feed them
    through claim and results.
- **Spec wording**: `sync` also rewords the Purpose of
  `develop/specs/embedding-queue.md` ("handed out to embedding workers"),
  which names the removed loop.

Alternatives considered:
- Keeping the loop behind a setting as a built-in CPU fallback: two embedding
  paths to keep equal; running the worker container on the server gives the
  same fallback with one path (user, 2026-12-20).
- A CPU image plus an optional GPU override file: no current need; the GPU
  machine's role is the worker (user, 2026-12-20).
- Skipping only at claim time: rescans of unchanged sources would stay
  running until the GPU machine runs (user, 2026-12-20).

## Milestones

### M1: Skip unchanged parts when queued (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] Through `POST /queue/add`, an unchanged part of a non-forced run does not enter the queue and raises the discovered and indexed counts; a changed part, or any part of a forced run, enters the queue (QUEUE-004); covered by tests
- [x] A Paperless scan applies the same check (QUEUE-004); covered by a test with the Paperless client mocked
- [x] A part queued while unchanged-but-not-yet-indexed and indexed by another run before it is claimed is skipped at the claim (QUEUE-004); covered by a test

**Implementation Details:**
- `server/api/app/part_skip.py` (new):
  - `is_unchanged` moved here from `routes/embedding.py`, which imports it for the claim-time check.
  - `queue_or_skip(part, run_id)` queues a part or completes it at once.
    - An unchanged part of a non-forced run is marked processed in the run, and the discovered and indexed counts rise. Being marked keeps its chunks at the run's cleanup.
    - A part that was already marked in this run returns "already handled", so a part discovered twice is counted once.
- `POST /queue/add` uses it and answers `{"status": "skipped"}` for a skipped part. The client only checks the HTTP status.
- `routes/paperless.py` (`paperless_discovery_task`) uses it too.
  - At the end of discovery the task now calls `stop_discovery` and `complete_run_if_done`, like `POST /runs/discovering_stopped`.
  - Before, it set `is_discovering=0` with `update_status(…, "running")`, never checked completion, and left that to the server's loop. A scan with only unchanged parts would never have completed without the loop.
  - It also no longer resets an interrupted run to `running`.
- Tests: `tests/test_queue_skip.py`, 9 tests through the real app (`api` fixture of `tests/test_embedding_leases.py`), in the unit list:
  - `/queue/add` with unchanged, changed, new and forced parts;
  - a part skipped twice in one run;
  - an unchanged rescan that completes when discovery stops;
  - the claim-time skip of a part indexed after queuing;
  - two Paperless scans with a fake source: mixed parts, and unchanged parts only.

  Verified non-vacuous by switching off one piece at a time; each made its tests fail:
  - the skip at queuing (5 tests);
  - the force flag (1);
  - counting a re-skipped part once (1);
  - the skip in Paperless scans (2);
  - completion after Paperless discovery (1);
  - the skip at claim time (3).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 375 passed. Full suite 461 passed, 17 failed, 1 collection error; the failures are the same as before.

### M2: The server no longer embeds documents (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] Starting a run with two changed parts and stopping its discovery leaves the run running, both parts pending and the vector store empty; no background task is started (RUNS-003, RUNS-002); covered by tests
- [x] A stop request interrupts a running run at once; claims skip its parts until it is resumed, then hand them out (RUNS-003, QUEUE-001); covered by a test
- [x] `POST /ingest/document_part` and `GET /queue/next/{run_id}` answer 404, and `server/api/app/routes/ingest.py` and `get_next_document_part_from_queue` are gone (RUNS-003, QUEUE-001); covered by a test and `grep`
- [x] The T1.3 race tests pass against `claim_document_parts`; the moved skip, loop and comparison tests pass (QUEUE-001, WORKER-002); listed in the Implementation Details

**Implementation Details:**
- `server/api/app/routes/runs.py`:
  - `run_indexing_process` is removed, together with the `torch` import.
  - `start_indexing_run` and `resume_indexing_run` take no `BackgroundTasks` and start nothing. Callers in `paperless.py` and `documents.py` are adjusted; the latter built a `BackgroundTasks` itself that never ran.
  - New `stop_run` serves `request_stop` and `stop_latest`. It sets the stop request and marks a *running* run interrupted. A finished run keeps its status: before, `request_stop` set `interrupted` on any run and `stop_latest` set none.
  - `resume` clears the stop request through `set_run_resume`, as before.
- Removed:
  - `server/api/app/routes/ingest.py` (`POST /ingest/document_part`) and its router;
  - `GET /queue/next/{run_id}`;
  - `get_next_document_part_from_queue` and `LOOP_LEASE_SECONDS`;
  - `run_completion._empty_cuda_cache`.
- Tests of removed code, moved:
  - `tests/test_queue.py`: the two T1.3 race tests claim with `claim_document_parts` (helper `_claim_one`) on a running run. The race assertions are unchanged.
  - `tests/test_ingest_skip_logic.py` (8 tests): the same scenarios run end to end. A scan queues the part through `POST /queue/add`, the worker from `server/worker` embeds it, and a later scan is checked by the skip at queuing. Scenarios:
    - first scan;
    - unchanged rescan skipped, counted and completed;
    - changed checksum, extractor version or extractor name queued;
    - forced run queued and re-embedded;
    - indexed count.
  - `tests/test_api_integration.py`: documents are indexed through `/queue/add` and a worker; the fixture fixes the server identity as in the lease tests. The four ingest-route tests become:
    - queue and worker index a part;
    - the second scan is skipped;
    - a changed checksum is queued;
    - `POST /ingest/document_part` and `GET /queue/next/…` answer 404. This replaces "unknown run id returns 404", a check of the removed route.

    The 8 search tests still fail on the missing `search_sessions` table, as before. Their indexing steps now pass.
  - `tests/test_embedding_leases.py`:
    - The loop claim test is now a claim test.
    - The loop-waits test is now RUNS-002's first two scenarios: discovery stops with a leased part, the run stays running, then completes after the result.
    - The force-flag test no longer patches the loop.
  - `tests/test_embedding_worker.py` (WORKER-002): two workers embed the same part, the second in a forced run. The chunks are equal and replaced, not duplicated.
- New `tests/test_server_without_embedding.py` (5 tests, in the unit list):
  - A started run, and a resumed one, keeps its parts pending and the store empty. FastAPI's test client runs background tasks before returning, so a loop would have embedded them.
  - `request_stop` and `stop_latest` interrupt at once, claims skip the run's parts, and resume hands them out.
  - A stop leaves a completed run completed.
- Checks that the tests are not vacuous:
  - Against the previous commit, every new test hangs at `start_indexing`, because the old loop starts and waits.
  - With the interrupt removed, the stop tests fail (2).
  - With the interrupt applied to any status, the completed-run test fails (1).
  - With resume no longer clearing the stop request, the stop tests fail (2).
- `grep` finds no `get_next_document_part_from_queue`, `run_indexing_process`, `ingest_document_part` or `LOOP_LEASE_SECONDS` in `server/`, `client/`, `core/`, and no caller of the removed routes in the clients.
- For sync: the ROADMAP *Later* entry "Replace the busy-poll indexing loop" (T4.3) is resolved by this change.
- Tests (dev machine, scratch venv): `run_tests.sh unit` 380 passed. Full suite 466 passed, 17 failed, 1 collection error; the failures are the same as before.

### M3: CPU-only server image (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `docker compose -f docker-compose.server.yml config` shows no `runtime: nvidia`, GPU reservation or `NVIDIA_*` variable (SEARCH-006); command output
- [x] The server image builds with the CPU build of PyTorch, `torch.cuda.is_available()` is false in it, and `import sentence_transformers` works (SEARCH-006) (manual)
- [x] README describes the server as CPU-only, with documents embedded by the worker (SEARCH-006, RUNS-003); checked by reading it

**Implementation Details:**
- `server/Dockerfile` installs only `torch`, from `https://download.pytorch.org/whl/cpu`. Before, it installed `torch`, `torchvision` and `torchaudio` from the cu121 index; nothing imports the other two.
- `docker-compose.server.yml`:
  - `runtime: nvidia`, the GPU reservation and `NVIDIA_VISIBLE_DEVICES` / `NVIDIA_DRIVER_CAPABILITIES` are gone.
  - `LOSEME_USE_CUDA=false` is set in `environment`, which overrides an older `.env.server` that still says `true`.
  - `.env.server.example` explains this.
- Compose check, on the dev machine with a placeholder `LOSEME_HOST_ROOT`: `docker compose -f docker-compose.server.yml config` exits 0, with no line matching `nvidia|gpu|capabilities|runtime`, and `LOSEME_USE_CUDA: "false"`. Only those lines were printed, because the config contains `.env.server` values.
- Image check: built on the dev machine (no GPU) as `loseme-server:cpu-check` (3.24 GB) and run with `--network none`:
  - `torch 2.16.0+cpu`, `cuda available: False`;
  - `sentence_transformers` 5.7.0 and `FlagEmbedding` import;
  - torchvision is not installed;
  - `api.app.main` imports.

  The ROADMAP *Later* entry "Server image: torchvision does not match torch" is resolved by this; for sync. The manual check on MasterMind follows in M4, where the image is built there anyway.
- README:
  - the component table now lists the server as CPU-only and adds the embedding worker;
  - the queue paragraph says the server no longer embeds and unchanged parts are skipped at queuing;
  - the prerequisites now name the GPU only for the worker;
  - `LOSEME_USE_CUDA` in the server table is now ignored by the server;
  - section 3 is no longer "optional", since documents are only indexed while a worker runs, and it no longer says the server embeds as well.
- Found on the way: `docker-compose.worker.yml` requires the NVIDIA runtime. The decision's CPU fallback (the worker on the server machine) therefore needs a variant without it. It is in Follow-ups and ROADMAP *Later*, and the README says so.

### M4: Search and indexing on the CPU server (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] With the CPU-only server on the GPU machine, `python -m scripts.eval_search` shows unchanged hit@1/5/10 and MRR@10 against the latest report and a median latency below 1 second (SEARCH-006) (manual)
- [x] A scan of a filesystem source with new documents, with the worker running, completes, and the documents are found by search (RUNS-003, RUNS-002) (manual)
- [x] A rescan of the same source without force and without a worker running completes (QUEUE-004) (manual)

**Implementation Details:**
- Manual checks on MasterMind, CPU-only server at commit `5f98947`, run by Ben from 2026-12-20 to 2026-12-23:
  - **Eval** (`scripts.eval_search` with `eval/` mounted, `--compare eval/reports/20261220-105852-cpu.json`):
    - 15 queries, BGE-M3, `qdrant-dense-sparse`, 85,314 points;
    - hit@1 0.267, hit@5 0.467, hit@10 0.667, all +0.000; MRR@10 0.392 (+0.001); no query gained or lost a hit@10;
    - latency p50 88 ms, p95 113 ms; model load 2.6 s.

    A run a few minutes earlier (same commit and index) showed hit@1 0.333 and MRR@10 0.425: one query's top hit differed between identical runs. hit@10 was the same in all runs. The cause was not examined.
  - **Scan with the worker running**, a filesystem source plus one new text file:
    - the run went from 194 to 195 discovered and completed with 195/195;
    - the worker submitted exactly one part (1 chunk); the 194 unchanged parts were skipped at queuing;
    - search found the new file.
  - **Rescan of the same source without force, worker stopped:** completed with 195/195 and nothing queued.
  - **Server start:** right after the rebuild the server did not answer at first, and the worker logged `Connection refused` with backoff. Once the server ran, the worker restarted, connected and claimed (200).

## Follow-ups
- Worker without a GPU: a worker Compose file or override without the NVIDIA runtime, for the CPU fallback of NO-TICKET.three-tier-split (ROADMAP *Later*).

## Open questions
- None; the three design choices were decided with the user on 2026-12-20.
