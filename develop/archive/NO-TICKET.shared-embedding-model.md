---
ticket: NO-TICKET
title: One embedding model per server process
status: archived
scope: python
affects: []
supersedes: []
created: 2026-12-09
archived: 2026-12-09
---

# One embedding model per server process

## Motivation
Every `POST /search` and `POST /search/chat` builds a new embedding provider,
which loads BGE-M3 from the Hugging Face cache again. The eval runs measured
this load at about 0.9 s, ten times the 82 ms a CPU-only search now takes
(NO-TICKET.bgem3-batch-probe). Each search also allocates a fresh copy of
the model (about 2 GB in fp32 on CPU) until garbage collection frees it.

The server already loads several copies at startup, because the provider is
built separately in each place that needs it:
- the ingest route, at import time;
- the hybrid Qdrant store, once for the vector size at import time and once
  in its constructor;
- the plain Qdrant store, for the vector size at import time;
- the semantic chunker, whose parameter annotation calls the builder, so
  importing the module loads a model;
- the chunker factory, when the semantic chunker is configured.

On the planned CPU-only server (three-tier split) memory and per-search
latency both matter, so the process should hold exactly one model.

## Scope
In scope:
- Building the embedding provider at most once per process; every caller
  (search, chat, ingest, vector stores, semantic chunker, eval script) gets
  the same instance.
- Fixing the semantic chunker's parameter annotation so that importing the
  module no longer builds a provider.
- Unit tests that pin both.
- Measuring search latency and model loads on the GPU machine.

Out of scope:
- Loading the model lazily or unloading it when idle.
- Reworking the import-time construction in the ingest route and the vector
  stores beyond sharing the instance (moving it to app startup is a larger
  refactor).
- Thread safety beyond what PyTorch inference already gives: concurrent
  forward passes on one model in `no_grad` mode are safe; the search routes
  are `async` and run the encoding on the event loop, so searches do not
  overlap each other.
- Batch embedding at indexing time and the unused `LOSEME_USE_CUDA` device
  (roadmap *Later*).

## Delta
None — no behavior change. Search results and embeddings are identical;
only latency and memory change.

## Design
`wiring.build_embedding_provider` caches its result (`functools.cache`), so
the first call builds the provider and every later call returns the same
instance. All construction sites already go through this function, so no
caller changes. `storage.vector_db.runtime.get_embedding_provider` keeps
delegating to it.

The configuration (`EMBEDDING_MODEL`) is read once at import of `wiring`
and never changes in a running process, so a cache without arguments is
correct.

`SemanticChunker.__init__` annotates `embedder` with
`build_embedding_provider()`, a call, which Python evaluates when the module
is imported. The annotation becomes the `EmbeddingProvider` type.

Tests that patch `wiring.build_embedding_provider` or
`storage.vector_db.runtime.get_embedding_provider` keep working: patching
replaces the cached function. New tests call `cache_clear()` around
themselves so no cached provider leaks between tests.

Alternatives considered:
- Caching only in `runtime.get_embedding_provider`: fixes search but leaves
  the duplicate copies at startup.
- Building the provider in the FastAPI lifespan and passing it around:
  cleaner, but touches every construction site; not needed for the gain.

## Milestones

### M1: Shared provider instance (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] Two calls to `build_embedding_provider` (and to `runtime.get_embedding_provider`) return the same instance and construct the provider once; covered by a test in `tests/test_embeddings.py` with a fake `FlagEmbedding` module, which fails without the change
- [x] Two `POST /search` requests construct the provider at most once; covered by a test in `tests/test_embeddings.py`, which fails without the change
- [x] Importing `pipeline.chunking.semantic_chunker` constructs no provider; covered by a test, which fails without the change

**Implementation Details:**
- `server/wiring.py`: `build_embedding_provider` is wrapped in `functools.cache`; no caller changed.
- `server/pipeline/chunking/semantic_chunker.py`: `embedder` is annotated with `EmbeddingProvider` and the module no longer imports the builder.
- The annotation bug only fires on Python 3.11 (the server image), which evaluates annotations at import; Python 3.14 (dev venv) evaluates them lazily (PEP 649). The test therefore also reads the annotations with `inspect.get_annotations`, so it fails without the fix on both versions.
- `tests/test_embeddings.py`: `TestSharedEmbeddingProvider`, 3 tests, using a fake BGE-M3 model that counts its constructions. The search test calls the `POST /search` handler directly twice (no HTTP client) with an in-memory store and a temporary metadata DB. The fixture rebinds the real builder in `storage.vector_db.runtime`, because other test files import it while the builder is patched and leave the mock bound there. Verified non-vacuous: all 3 fail without the change (2 instead of 1 provider, 2 extra loads for two searches, 1 load from the chunker annotation).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 293 passed. Full suite 377 passed, 19 failed, 1 collection error, identical to before except the 3 new tests. The new tests pass whether `tests/test_search_eval.py` and `tests/test_api_integration.py` run before or after them.

### M2: Measure on the GPU machine (Status: ✅ DONE)
The user restarts the server with this change and runs a few searches.

**Acceptance Criteria:**
- [x] Repeated searches no longer load the model: on the GPU machine, every search after the first takes under 100 ms (manual; replaced the log-line criterion on 2026-12-09, see Implementation Details)
- [x] The response time of a repeated `POST /search` on the GPU machine is recorded before and after the change (manual)
- [x] The server container's memory after startup is recorded before and after the change (manual)

**Implementation Details:**
- Measured by the user on 2026-12-09 on the GPU machine. Before: `NO-TICKET-bgem3-batch-probe`. After: this branch. Each run rebuilt and restarted the server, then sent four `POST /search` requests through the real API (the fourth repeats the first query and hits the semantic cache).

  | | before | after |
  |---|---|---|
  | search times | 1.33, 1.38, 1.22, 1.10 s | 0.41, 0.025, 0.073, 0.099 s |
  | RAM after startup | 1.55 GiB | 0.93 GiB |
  | RAM after 4 searches | 2.47 GiB | 1.61 GiB |
  | GPU memory after startup / after 4 searches | 130 / 1414 MiB | 130 / 1414 MiB |

- Before, each search took 1.1–1.4 s, nearly all of it model loading. After, only the first search is slower (0.41 s: it moves the model to the GPU). The later ones take 25–100 ms, including session and cache handling.
- GPU memory is the same in both runs: the old version freed each search's model copy before the next one, so it never held more than one copy on the GPU. The cost was load time and RAM churn, not GPU memory.
- The first criterion asked for the log line `Using BGEM3 embedding model` to appear once. It cannot appear at all: `main.py` imports the routes, which build the model, before it calls `logging.basicConfig`, so INFO messages logged during import are dropped in both versions. With the user's go-ahead the criterion was replaced by the per-search time, which shows the same thing.

## Follow-ups
- INFO log messages from module imports are lost: `server/api/app/main.py` configures logging only after importing the routes, which already log (for example the embedding model choice).

## Open questions
