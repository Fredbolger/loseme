# Roadmap: LoSeMe

Where the work stands and what comes next: milestones reached, work in
progress, the next steps and the open work for later (the backlog). This is
**not** a spec: current behavior is in `develop/specs/`, the product context
in `develop/VISION.md`. Updated by `sync` and `implement`
(`develop/WORKFLOW.md`), and by hand when priorities change.

Items marked *legacy* come from documents written before this workflow, kept
in `develop/archive/legacy/`; their task IDs (T1.3, …) refer to
`LOSEME_ARCHITECTURE_SPECS.md` there.

## Milestones reached

- Split server / client / core containers, API-key auth, resumable indexing runs
- Thunderbird, filesystem and Paperless-ngx sources
- Weighted hybrid search (BGE-M3), search history, server-side LLM answers
- Next.js client (`client/npm/web-next`)
- ML labels MVP: definitions, options, assignments, labels UI, CSV export script
- Regression tests for the known queue/runs bugs (legacy T0.1)
- Path translation consolidated in `loseme_core` (legacy T3.1); Thunderbird
  preview import fixed (legacy T1.2); chunker loads the embedding model only
  when needed (legacy T4.1)
- Spec-driven workflow set up; legacy plans archived (2026-12-06)
- Search evaluation set and script (`scripts.eval_search`) with a CPU/GPU
  baseline on the BGE-M3 hybrid collection (2026-12-09)
- BGE-M3 encodes single texts without the 256-copy batch probe: search
  82 ms p50 on CPU (was 2.1 s), about 94× faster chunk embedding on the GPU
  (2026-12-09)
- One embedding model per server process: search 25–100 ms on the GPU
  (was 1.1–1.4 s with a model load per request), about 0.6 GiB less RAM
  (2026-12-09)
- Storage mode `qdrant-dense-sparse` without ColBERT: 1.2 GB instead of
  111 GB, exact dense search, one result per document part; hit@10 0.667
  instead of 0.733 on the eval set. The query-time reranker of
  NO-TICKET.vector-storage-size was dropped: none met 1 s on the CPU without
  hurting quality (2026-12-20)

## Now

Nothing in progress.

## Next

### Living specs for the existing capabilities
Derive one living spec per capability from the current code, each as a
`scope: none` change with a `NEW SPEC` Delta (`refine` → `sync`). Proposed
list in the hand-over of the workflow setup: ingestion runs, sources, search,
previews, LLM answers, ML labels, API auth.
Source: workflow setup, 2026-12-06

### Three-tier split: server without GPU, occasional GPU worker
Today one server container embeds everything and expects a GPU. The vision
splits this: an always-on amd64 server (Ryzen, no GPU) stores the databases,
embeds only queries and holds new documents; a GPU machine that is switched
on occasionally embeds the backlog in bulk. Decided in
NO-TICKET.three-tier-split (option A: the GPU worker pulls leased batches
over the server API); the storage side is done (NO-TICKET.vector-storage-size,
dense + sparse only). Its first two changes are done:
NO-TICKET.embedding-leases (leased queue, `POST /embedding/claim` and
`/embedding/results`) and NO-TICKET.gpu-embedding-worker (worker container,
`docker-compose.worker.yml`). Next: `refine` the remaining two, in order
cpu-query-server → pending-embedding-status.
Source: Ben, 2026-12-06 (`develop/VISION.md`)

### Versioning across server, worker and clients
Only the root `VERSION` is maintained; the package versions (`server/`,
`core/`, `client/` pyproject, web client `package.json`) stay at 0.1.0, and
nothing at runtime tells which version runs where. Server, GPU worker and
clients are built and deployed on different machines at different times.
Run a `design` session after NO-TICKET.cpu-query-server. Options raised:
one version from `VERSION` for all parts, a `/version` endpoint with a
protocol version that worker and clients check, the build (version, commit)
stamped into every image, per-part versions with a compatibility table.
Source: Ben, 2026-12-20

### Correctness bugs in queue, runs and rescan
`clear_queue` calls the wrong function (T1.4), rescans share the literal run
id `reindexing_run` (T1.5), blocking `httpx.get` inside the async rescan
route (T1.6). Their regression tests in `tests/test_queue.py` currently fail
on purpose. (The queue claim race, T1.3, was fixed by
NO-TICKET.embedding-leases.)
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 1)

### Missing imports in core filesystem model
`FilesystemIndexingScope.hash()` uses `json` and `hashlib` without importing
them (T1.1).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 1)

### Auth hardening
Timing-safe API-key comparison (T2.1); `/llm/generate*`, `/llm/config` and
`/llm/debug` are exempt from auth (T2.2); CORS allows `*` and the legacy web
UI reads the API key from `localStorage` (T2.3).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 2)

### Decide the fate of the legacy web UI and of server-side previews
Needs a `design` session: keep, archive or delete `client/web/` (it is still
built as the `ingest-sidecar` image); whether server-side previews for
filesystem/Thunderbird files are dead code (they were fixed on 2026-12-05
rather than deleted). Blocks T2.3 (client part), T3.4, T3.5, T5.2.
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (T3.0)

## Later

### Client shows API errors as "No monitored sources yet"
The Next.js dashboard has no error state: a 401 (wrong API key) or an
unreachable `LOSEME_API_URL` looks exactly like an empty source list.
Source: Ben, 2026-12-06

### Paperless documents outside an edited scope are never removed
Stale cleanup matches runs by their exact scope, so after a Paperless source's
filters are edited, documents that no longer match stay in the index.
Source: NO-TICKET.paperless-filter-or (Follow-ups)

### Queue keeps rows of deleted runs
Deleting a run leaves its queued parts, with their full text, in
`document_parts_queue` (about 5,230 orphaned rows on the GPU machine). Delete
them with the run, and clean up existing orphans once.
Source: NO-TICKET.embedding-leases (Follow-ups)

### Orphaned chunks of re-indexed parts
Until NO-TICKET.embedding-leases M3, re-indexing a changed part never deleted
its old chunks from Qdrant. Find them with `server/api/app/audit_orphan_chunks.py`
and clean them up once on the GPU machine.
Source: NO-TICKET.embedding-leases (Follow-ups)

### Changed parts keep their first checksum
`upsert_document_part` does not update `checksum` (nor `source_type`,
`source_instance_id`, `device_id`, `created_at`) of an existing part, so a
changed part looks changed again and is re-embedded on every scan.
Source: NO-TICKET.embedding-leases (Follow-ups)

### Quieter worker log
The embedding worker logs one `httpx` INFO line per request, so an idle
worker writes a line every 30 seconds. Lower the `httpx` logger to WARNING
in `python -m worker`.
Source: NO-TICKET.gpu-embedding-worker (Follow-ups)

### Worker reuses an existing model cache
On a machine that runs server and worker, the worker downloads the model a
second time into its own volume (about 2.3 GB, 4.5 minutes on the GPU
machine). An optional setting for an existing cache volume would avoid it.
Source: NO-TICKET.gpu-embedding-worker (Follow-ups)

### Scan dialog reappears in the web client
After "Scan" on the Sources tab, the re-index dialog kept reappearing after a
choice, although only one run per choice reached the server. Not reproduced
yet.
Source: NO-TICKET.embedding-leases (Follow-ups)

### Web client tests and lint are broken
`lib/source-tree.test.ts` and `lib/merge-search-results.test.ts` use wrong
`../` import paths and fail to load; there is no ESLint config, so
`npm run lint` stops at an interactive prompt.
Source: NO-TICKET.paperless-filter-or (Follow-ups)

### Split eval latency into embedding and search time
The eval report only has total latency per query.
Source: NO-TICKET.search-eval-set (Follow-ups)

### Batch chunks per embedding call at indexing time
Indexing encodes one chunk per call (38 ms per chunk on the GPU); batching
several chunks would use the GPU far better, for the GPU worker of the
three-tier split.
Source: NO-TICKET.bgem3-batch-probe (Follow-ups)

### BGE-M3 provider ignores LOSEME_USE_CUDA
The provider computes a device from the setting but never passes it to the
model; FlagEmbedding uses CUDA whenever available. Use it or remove it.
Source: NO-TICKET.bgem3-batch-probe (Follow-ups)

### Server drops INFO logs written during startup imports
`main.py` calls `logging.basicConfig` only after importing the routes, so
messages such as the embedding model choice never reach the log.
Source: NO-TICKET.shared-embedding-model (Follow-ups)

### Remove the ColBERT compaction script
`server/scripts/clean_qdrant.py` is an unused one-off script for option C of
NO-TICKET.vector-storage-size, which was rejected.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### Vector store export is broken
`GET /database/export-vector-store` fails for every Qdrant store (the hybrid
store calls a method `qdrant-client` lacks; dense-sparse does not implement
it). Replace with Qdrant snapshots or remove.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### Server image: torchvision does not match torch
Importing `sentence_transformers` fails in the image (`torchvision::nms does
not exist`), so `sentence-transformer:` embedding models are broken there.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### qdrant-client and Qdrant server versions drift apart
Client 1.20 against server 1.16.3 triggers an incompatibility warning; pin
the client or upgrade the server.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### Eval reports model load time as zero
Since the shared embedding model, the provider is built before the eval's
timer starts.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### Delete the old ColBERT collections after the Ryzen check
`chunks` (111 GB) is kept so `qdrant-hybrid` can be switched back to;
`chunks1` (9.9 GB) is a leftover of `clean_qdrant.py`. Delete both once
`qdrant-dense-sparse` is confirmed on the Ryzen server.
Source: NO-TICKET.dense-sparse-collection (Follow-ups)

### Exact dense search grows linearly with the index
`qdrant-dense-sparse` scans all dense vectors per query (about 10 ms at 85k
chunks on the GPU machine's CPU). If the index grows tenfold, switch to HNSW
with `hnsw_ef` 512, which gave the same quality in the experiment. The int8
copies of the dense vectors are then the only use of the quantization.
Source: NO-TICKET.dense-sparse-collection (M5)

### Grow the search eval set to 20–30 queries
The baseline uses 15 queries, so one query moves hit@10 by almost 7 points.
English queries are the weak spot (hit@10 0.43).
Source: NO-TICKET.search-eval-set (Follow-ups)

### Encrypt Paperless API tokens at rest
`api_token` in `paperless_connections` is stored in plaintext (T2.4); needs a
key-rotation decision.
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 2)

### Guard destructive vector-store clears
Require a confirm body and audit log for routes that clear the vector store
(T2.5). No route calls `clear()` today; revisit when one does.
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 2)

### Remove duplicated scope models in the client
`ThunderbirdIndexingScope` and `FilesystemIndexingScope` exist in both
`client/sources/` and `core/loseme_core/` (T3.2, T3.3).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 3)

### Link document parts to their source by id
Stats per source join on `scope_json`, which breaks when key order differs;
add a `source_id` column with backfill (T4.2, risky).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 4)

### Worker without a GPU
The CPU fallback of NO-TICKET.three-tier-split (worker on the server machine)
needs a worker Compose file or override without `runtime: nvidia` and the
GPU reservation; `docker-compose.worker.yml` requires them.
Source: NO-TICKET.cpu-query-server, 2026-12-20

### Replace the busy-poll indexing loop
`run_indexing_process` polls with `time.sleep(0.01)`; Celery vs. a lighter
mechanism needs a decision (T4.3).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 4)

### Add metadata DB indexes
Indexes on `document_parts(source_type)`, `(chunker_name, chunker_version)`,
`(scope_json)` (T4.4).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 4)

### Sanitize email HTML in previews
Strip scripts, event handlers and `javascript:` URLs from `body_html` before
it reaches `srcdoc` (T5.1).
Source: legacy `LOSEME_ARCHITECTURE_SPECS.md` (Phase 5)

### ML labels phase 2
`GET /ml-labels/export` (JSONL for training; decide where document text
comes from), bulk-assign labels from the Sources list.
Source: legacy `ml-labels-implementation-plan.md` (§9)

### Next.js client bugs (unverified)
Reported July 2026, status unknown: scan only works with forced re-index;
chunk slider indicator misplaced; detail-view previews unsupported; search
errors; LLM generation fails; Paperless source dialog does not show or load
the current tags/document types.
Source: legacy `bugs.md`, `bugs_detailed.md`

### Failing tests on feature/search-history
`tests/test_search_sessions.py` imports a missing `tests.helpers`; 8 search
endpoint tests and 2 preview tests fail (besides the intended queue
regression tests).
Source: Ben, 2026-12-06

### Repository clean-up
Untrack `core/loseme_core.egg-info/`; remove stray files (`tools.json`,
`tools.jsonclear`, `server/Dockerfile.bak`, `client_tree.txt`,
`labels_export.csv`, `test_paperless_quick.py`,
`client/npm/mnt/user-data/outputs/`); the unused `LOSEME_CROSS_ENCODER_MODEL`
setting; the README lists too few auth-exempt paths.
Source: Ben, 2026-12-06

### Retire Raspberry Pi server builds
The server moved from a Raspberry Pi to an amd64 Ryzen; `server/Dockerfile.pi`
(and `client/Dockerfile.pi`, if no client runs on a Pi any more) may be
obsolete. The Drone pipeline itself still runs on an arm64 runner.
Source: Ben, 2026-12-06

### Reconcile master with feature/search-history
`master` has the path module as `loseme_core/path_translation.py`, the branch
as `loseme_core/docker_path_translation.py`; keep the branch's on merge.
Source: Ben, 2026-12-06
