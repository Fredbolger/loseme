---
ticket: NO-TICKET
title: Search evaluation set
status: archived
scope: python
decision: NO-TICKET.vector-storage-size
affects: []
supersedes: []
created: 2026-12-06
archived: 2026-12-09
---

# Search evaluation set

## Motivation
NO-TICKET.vector-storage-size drops the stored ColBERT vectors and may add
a CPU reranker. Its MUSTs require that search quality does not drop
noticeably and that a search stays within about one second on the CPU
server. Neither can be judged without a fixed set of real queries and a
repeatable measurement, and the baseline must be taken on today's ColBERT
collection before it is replaced.

## Scope
In scope:
- A JSON format for an evaluation set: real queries, each with one or more
  expected documents named by a fragment of their source path (a file path
  part or an email's Message-ID).
- A command that runs every query through the same search path as
  `POST /search` (query embedding, vector search, and any later rerank)
  inside the server container, and reports hit rate in the top 10, mean
  reciprocal rank and search latency.
- Forcing CPU-only execution for the measurement, so latency can be
  measured on the GPU machine as a stand-in for the CPU server.
- A JSON report per run and a comparison of two reports.
- The personal eval set stays out of git; the repo gets a made-up example.
- A baseline report on the current ColBERT collection.

Out of scope:
- Changing search behavior, the vector store or the API.
- Search history and the semantic cache: the command does not create
  search sessions.
- Fixing `POST /search` building a new embedding provider (and loading the
  model) on every request: a separate change, done before the 1-second
  check of NO-TICKET.vector-storage-size (user, 2026-12-06). Until then the
  eval command reports model load time separately.
- LLM answers.

## Delta
None — no behavior change.

## Design
Follows NO-TICKET.vector-storage-size ("Resulting changes": search-eval-set).

- **Eval set file**: JSON, default path `eval/search_eval.local.json`
  (git-ignored via `eval/*.local.json`); a committed
  `eval/search_eval.example.json` shows the format with made-up entries:
  `{"queries": [{"id": "tax-2024", "query": "Steuerbescheid 2024",
  "expected": ["Steuer/2024/Bescheid"], "lang": "de"}]}`. `id` is unique,
  `expected` is non-empty, `lang` optional (for per-language breakdown).
- **Matching**: a result matches if any `expected` fragment is a substring
  of its `source_path`. A query hits at k if one of its top-k results
  matches; its reciprocal rank is 1/rank of the first match (0 if none).
- **Search path**: the command embeds each query once with the configured
  provider and calls the same internal search function `POST /search` uses,
  so a later reranker is measured automatically; it does not call the HTTP
  route, so no search sessions or cache entries are written. The embedding
  provider is built once before the timed loop (the route currently
  rebuilds it per request; that cost is reported separately as model load
  time, not hidden).
- **Latency**: per query, wall time of embed + search; one untimed warm-up
  query; report p50, p95 and max.
- **CPU only**: `--cpu-only` hides all GPUs before any model is loaded
  (`CUDA_VISIBLE_DEVICES` empty) and records the device actually used in
  the report. `LOSEME_USE_CUDA=false` alone is not enough: the BGE-M3
  provider computes its device but does not pass it to the model.
- **Report**: JSON with timestamp, git commit, embedding model, vector
  storage, collection point count, device, k, per-query results (rank of
  first match, top-k source paths) and aggregates (hit@1, hit@5, hit@10,
  MRR@10, latency p50/p95/max, model load time). `--compare old.json`
  prints aggregate differences and queries that gained or lost a hit at 10.
- **Invocation**: `docker compose -f docker-compose.server.yml run --rm
  server python -m scripts.eval_search [--set …] [--cpu-only] [--output …]
  [--compare …]`; the module lives in `server/scripts/` like the other
  maintenance scripts. Pure functions (loading, matching, metrics,
  comparison) are separate from the search call so they are unit-testable.

Alternatives considered:
- Calling `POST /search` over HTTP: rejected, it writes search history and
  may answer from the semantic cache.
- Expected documents as document part IDs: rejected by the user as tedious;
  path fragments are readable and stable across re-indexing.
- YAML for the set: no YAML library in the server image; JSON needs none.

## Milestones

### M1: Eval set format and metrics (Status: ✅ DONE)
Loading, validation, matching, metrics and report comparison as pure
functions, without any model or vector store.

**Acceptance Criteria:**
- [x] Loading rejects a set with a duplicate `id`, an empty `expected` list or a missing `query`, naming the offending entry; covered by tests in `tests/test_search_eval.py`
- [x] hit@1/5/10 and MRR@10 are computed correctly for fixed fake results (match at rank 1, at rank 7, no match, several expected fragments); covered by tests
- [x] Latency aggregates (p50, p95, max) are correct for a fixed list of timings; covered by a test
- [x] Comparing two reports lists the aggregate differences and the queries that gained or lost a hit at 10; covered by a test
- [x] `eval/search_eval.example.json` exists, loads without errors, and contains no real personal data; `eval/*.local.json` is git-ignored (`git check-ignore eval/search_eval.local.json` succeeds)

**Implementation Details:**
- `server/scripts/eval_search.py` holds the pure functions: `parse_eval_set` / `load_eval_set` (errors name the entry as `entry N (id '…')` and, from a file, its path), `matches`, `first_match_rank`, `aggregate_ranks` (hit@1/5/10, MRR@10), `per_language`, `percentile` (nearest rank), `latency_stats` (ms), `compare_reports` and `format_comparison`. The runner (M2) will be added to the same module.
- Beyond the criteria: a blank fragment in `expected` and a missing `id` are rejected too; aggregates per `lang`; comparison also lists queries present in only one report and skips non-numeric aggregates.
- `.gitignore` also ignores `eval/reports/`, because reports list the top-k source paths of real queries.
- `tests/test_search_eval.py`: 30 tests, added to the unit list of `run_tests.sh` (it lists test files explicitly). The git-ignore test skips when no `git` binary is available (CI image). Verified non-vacuous: removing the ignore rule, the duplicate check or the MRR formula makes 5 tests fail.
- Tests (dev machine, scratch venv, Python 3.14): `run_tests.sh` unit 275 passed; integration stops at `TestSearchEndpoints::test_search_returns_200`, which already fails on `origin/feature/search-history` without this change. No real-data run needed for M1.

### M2: Runner against the live search path (Status: ✅ DONE)
The command that embeds the queries, calls the search function, times it
and writes the report.

**Acceptance Criteria:**
- [x] Running the command on the example set against the in-memory vector store with the dummy embedding provider writes a report with all fields of the Design; covered by an integration test in `tests/test_search_eval.py`
- [x] The command creates no search sessions: the session count in the metadata database is unchanged after a run; covered by a test
- [x] With `--cpu-only` the report records device `cpu` and no CUDA device is visible to the process; covered by a test that checks the environment and recorded device
- [x] The README's maintenance scripts table lists the command with its options

**Implementation Details:**
- `server/scripts/eval_search.py` gained the runner: `force_cpu_only` (sets `CUDA_VISIBLE_DEVICES=""` and `LOSEME_USE_CUDA=false` before any model import), `detect_device`, `git_commit` (`$LOSEME_GIT_COMMIT`, else `git`, else `unknown`; the image has no `.git`), `count_points` (Qdrant `count` on the store's collection, or the in-memory store's size), `run_queries` (one untimed warm-up, then embed + search timed per query), `build_report`, `format_report`, `evaluate` and the `main` CLI (`--set`, `--k`, `--cpu-only`, `--output`, `--compare`; exit code 2 on an invalid set).
- `evaluate` builds the embedding provider once (timed as `model_load_ms`) and calls the route's `_run_vector_search`, so a later reranker inside it is measured without changes here.
- Report fields as in the Design, plus `query_count`, per-language aggregates and per-query `latency_ms`. Default output `eval/reports/<timestamp>-<device>.json`.
- README: table row plus a "Search evaluation" section with the `docker compose run` command; `eval/` is not in the image, so it is mounted (`-v "$PWD/eval:/app/eval"`), and the commit is passed as `LOSEME_GIT_COMMIT`.
- Format strings avoid nested same-type quotes so the module parses on Python 3.11 (the image's version); checked with a 3.11 interpreter.
- Tests: 6 runner tests in `tests/test_search_eval.py` (36 in the file). The fixture patches the same builders as `test_api_integration.py`, because importing the search route imports the ingest route, which builds an embedder and store at import time. Verified non-vacuous: making the runner write a session or turning `force_cpu_only` into a no-op makes 3 tests fail.
- Tests (dev machine, scratch venv): `run_tests.sh` unit 281 passed; integration stops at the known `TestSearchEndpoints::test_search_returns_200`. Full suite 369 passed, 15 failed, identical to the failures on `origin/feature/search-history` without this change. Not yet run inside the Docker image on the GPU machine (first real run is M3).

### M3: Baseline on the current ColBERT collection (Status: ✅ DONE)
The user writes the real eval set; baseline reports are taken before
NO-TICKET.dense-sparse-collection replaces the collection.

**Acceptance Criteria:**
- [x] `eval/search_eval.local.json` holds 15 real German and English queries with expected documents (manual; reduced from 20–30 by the user on 2026-12-09, growing the set is a follow-up)
- [x] A baseline report on the current BGE-M3 hybrid collection exists, run on the GPU machine with `--cpu-only` (manual)
- [x] A second baseline report on the same machine with the GPU enabled exists, to separate model speed from CPU speed (manual)

**Implementation Details:**
- The set holds 15 queries so far (user, 2026-12-06); the criterion asks for 20–30.
- First baseline (user, 2026-12-06, GPU machine, current BGE-M3 hybrid collection): hit@10 0.46 (de) / 0.428 (en), MRR@10 0.24 (de) / 0.33 (en); latency p50 2000 ms with `--cpu-only`, 71 ms with the GPU.
- Provisional: some expected documents (Paperless) may not be embedded yet, so hit rates are likely understated. Also, Paperless parts have the source path `paperless:<document id>:<title>`, not the original file name; expected fragments for them must be the document id (`paperless:123:`, with the trailing colon so `12` does not match `123`) or part of the title.
- The set stays open until the expected fragments are checked against the actual source paths and the baseline is re-run once the server holds the full index (user: "Full eval will have to wait until the server is back").
- Final baseline (user, 2026-12-09, GPU machine, commit `cd2a033` with Paperless re-scanned using the OR filters of NO-TICKET.paperless-filter-or, 85 283 points, 15 queries, k=10). Quality is identical on both devices:

  | | hit@1 | hit@5 | hit@10 | MRR@10 |
  |---|---|---|---|---|
  | all | 0.333 | 0.733 | 0.733 | 0.486 |
  | de | 0.429 | 1.000 | 1.000 | 0.636 |
  | en | 0.143 | 0.429 | 0.429 | 0.262 |

  | Device | p50 | p95 | max | model load |
  |---|---|---|---|---|
  | `--cpu-only` | 2098 ms | 4121 ms | 4121 ms | 882 ms |
  | GPU | 70 ms | 127 ms | 127 ms | 863 ms |

  Reports: `eval/reports/20261209-145821-cpu.json` and `20261209-145845-cuda.json` (git-ignored). This supersedes the provisional first baseline; the gain (hit@10 de 0.46 → 1.0) follows the Paperless re-scan. English queries are the weak spot: 4 of the 7 have no hit in the top 10.
- Latency: the GPU run shows that vector search including the ColBERT rerank takes well under 71 ms, so nearly all of the 2 s CPU time is BGE-M3 query encoding. FlagEmbedding 1.3.2 already disables fp16 on CPU, so that is not the cause. Measured on the GPU machine's CPU, not on the Ryzen.

## Follow-ups
- Query embedding on CPU takes about 2 s at p50 (BGE-M3, GPU machine's CPU), already twice the 1-second MUST of NO-TICKET.vector-storage-size before any reranker. Needs a look at CPU inference (threads, ONNX or int8 query encoder, query-only output) and possibly a revisit of that decision; also re-measure on the Ryzen.
- The report only has total latency per query; splitting it into embedding and search time would make the cause of slow searches visible directly.
- The eval set has 15 queries instead of the planned 20–30 (user, 2026-12-09); grow it before comparing collections or rerankers, since one query moves hit@10 by almost 7 points. English queries need attention most.

## Open questions
