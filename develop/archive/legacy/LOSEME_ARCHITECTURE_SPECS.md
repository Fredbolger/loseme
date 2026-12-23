---
title: LoSeMe architecture remediation plan
status: partially-superseded
ticket: NO-TICKET
created: 2026-10-04
archived: 2026-12-06
---

# LoSeMe Architecture Remediation — Implementation Specs

Status: DRAFT — iterate before handing to agent
Owner: Fred
Priority order: correctness → security → duplication/maintainability → performance → UX
(per project principle: small targeted fixes precede rewrites)

Each ticket is self-contained: context, file(s), exact change, acceptance criteria,
and out-of-scope notes so an agent doesn't scope-creep into adjacent refactors.

---

## Phase 0 — Pre-flight (do first, blocks nothing else)

### T0.1 — Add regression tests before touching queue/runs code
**Why**: T1.3, T1.4, T4.3 all touch `document_parts_queue.py` / `runs.py`. No existing
test coverage for queue claim/consume or run_id collisions.
**Files**: `tests/test_queue.py` (new)
**Do**: Write tests that currently FAIL against the bugs in T1.3/T1.5 (two workers
claiming the same queue row; two rescans sharing `run_id="reindexing_run"`).
**Acceptance**: Tests fail on current `main`, documented as regression baseline.
**Out of scope**: Don't fix the bugs here — just capture them.
**✅ STATUS: COMPLETED**
- Created `tests/test_queue.py` with regression tests for T1.3 (race condition), T1.4 (wrong function call), and T1.5 (shared run_id)
- All tests correctly FAIL on current codebase, establishing regression baseline
- Committed on 2026-10-04: "Phase 0: Add regression tests for queue and runs bugs (T0.1)"

---

## Phase 1 — Correctness bugs (blocking, each independently shippable)

### T1.1 — Missing imports in `filesystem_model.py`
**File**: `core/loseme_core/filesystem_model.py`
**Change**: Add `import json`, `import hashlib` at top of file.
**Acceptance**: `FilesystemIndexingScope().hash()` and `.normalized()` execute without `NameError`.

### T1.2 — Broken import path in Thunderbird preview generator
**File**: `client/preview/generators/thunderbird.py`
**Change**: `from src.sources.base.docker_path_translation import host_path_to_container`
→ `from sources.base.docker_path_translation import host_path_to_container`
**Acceptance**: Generating a preview for a Thunderbird email via the client no longer raises `ModuleNotFoundError`.

### T1.3 — Queue claim race condition
**File**: `server/storage/metadata_db/document_parts_queue.py`
**Change**: Add a `status TEXT NOT NULL DEFAULT 'pending'` column via migration
(`server/storage/metadata_db/migrations/014_add_queue_status.py`). Rewrite
`get_next_document_part_from_queue` to atomically claim:
```sql
UPDATE document_parts_queue
SET status = 'claimed'
WHERE id = (SELECT id FROM document_parts_queue WHERE run_id = ? AND status = 'pending' ORDER BY created_at ASC LIMIT 1)
RETURNING *;
```
(SQLite 3.35+ `RETURNING`; confirm runtime SQLite version first — fall back to
`SELECT ... FOR UPDATE`-style two-step with `rowcount` check if unavailable.)
**Acceptance**: T0.1's two-worker test passes. No row is ever returned to two callers.
**Out of scope**: Do not introduce Celery/Redis here — that's T4.3.

### T1.4 — `clear_queue` passes wrong args
**File**: `server/api/app/routes/queue.py`
**Change**: In `clear_queue(run_id)`, replace
`get_all_document_parts_in_queue(run_id)` with
`get_all_document_parts_in_queue_for_run(run_id)`.
**Acceptance**: `DELETE /queue/clear/{run_id}` returns 200, not `TypeError`.

### T1.5 — Shared literal `run_id` on rescan
**File**: `server/api/app/routes/documents.py` (`rescan_document`)
**Change**: Replace `run_id = "reindexing_run"` with `run_id = str(uuid.uuid4())`.
Create the run via `create_run(...)` before queuing instead of assuming it exists.
**Acceptance**: Two concurrent `/documents/{id}/rescan` calls on different documents
produce two distinct `indexing_runs` rows with independent counters.

### T1.6 — Blocking HTTP call inside async route
**File**: `server/api/app/routes/documents.py` (`rescan_document`)
**Change**: Replace `httpx.get(...)` with
```python
async with httpx.AsyncClient() as client:
    client_response = await client.get(client_endpoint, timeout=30.0)
```
**Acceptance**: Load test (e.g. `hey -n 50 -c 10 http://localhost:8000/health`) shows
no latency spike on unrelated endpoints while a rescan is in flight.

---

## Phase 2 — Security

### T2.1 — Timing-safe API key comparison
**File**: `server/api/app/core/auth.py`
**Change**: `import hmac` → `if not hmac.compare_digest(key, _API_KEY):`
**Acceptance**: Existing auth tests pass; add one test asserting `hmac.compare_digest` is used (mock/patch check, or just code review — timing attacks aren't practically testable in CI).

### T2.2 — LLM routes bypass auth
**File**: `server/api/app/core/auth.py`
**Change**: Remove `/llm/generate`, `/llm/generate-nostream` from `_EXEMPT`. Keep
`/llm/health`, `/llm/models` exempt only if Fred confirms they leak no sensitive info.
**Acceptance**: `POST /llm/generate` without `X-API-Key` returns 401 when `LOSEME_API_KEY` is set.
**Decision needed from Fred before implementing**: should `/llm/models` stay public? (default: no)

### T2.3 — CORS wildcard + client-side API key
**Files**: `server/api/app/main.py`, `client/web/static/views/search/search-api.js`
**Change (server)**: Replace `allow_origins=["*"]` with an explicit list from a new
env var `LOSEME_CORS_ORIGINS` (comma-separated), default to the Next.js client origin only.
**Change (client)**: Remove `localStorage.getItem('apiKey')` usage in
`streamLLMFromServer`; this file is in the legacy `client/web/` app — if Phase 3's
decision is to retire it, this fix is superseded. If legacy client stays, route the
call through a same-origin proxy that injects the key server-side (mirror the
pattern in `client/npm/web-next/app/api/config/route.ts`).
**Acceptance**: `curl -H "Origin: https://evil.example" http://localhost:8000/health -v`
shows no `Access-Control-Allow-Origin: *` in response.
**Blocked by**: Phase 3 decision on legacy client.

### T2.4 — Paperless API tokens stored in plaintext
**File**: `server/storage/metadata_db/paperless_connections.py`
**Change**: Encrypt `api_token` at rest using `cryptography.fernet.Fernet` with a key
sourced from `LOSEME_SECRET_KEY` env var (new, required at startup if any Paperless
connection exists). Decrypt only inside `PaperlessApiClient` construction.
**Acceptance**: `sqlite3 metadata.db "SELECT api_token FROM paperless_connections"`
shows ciphertext, not a readable token. Existing connections migrate via a one-time
script (`server/scripts/encrypt_existing_paperless_tokens.py`) — do not silently break on upgrade.
**Decision needed from Fred**: key rotation strategy (out of scope for v1, note as follow-up).

### T2.5 — `ALLOW_VECTOR_CLEAR` is a deploy flag, not a request-time permission
**File**: `server/storage/vector_db/qdrant_store.py`, `server/api/app/routes/database.py`
**Change**: Require `X-API-Key` (already enforced) **and** a request body
`{"confirm": true, "reason": "<string>"}` for any route that can call `.clear()`.
Log `reason` + timestamp + caller IP to a dedicated audit log file.
**Acceptance**: Clearing the vector store without the confirm body returns 400.
A log line is written on successful clear.

---

## Phase 3 — Duplicated code (decision-gated, do not start without sign-off)

### T3.0 — DECISION REQUIRED before any Phase 3 work
State explicitly, in writing, before the agent proceeds:
1. Canonical location for shared models: `core/loseme_core/` (recommended — confirm).
2. Fate of `client/web/` (legacy JS client) vs `client/npm/web-next/`: archive, delete, or keep both? (recommended: archive to `legacy/client-web/`, stop building it in `docker-compose.client.yml`).
3. Fate of `server/preview/` vs `client/preview/` duplication: confirm server-side
   preview generation is actually dead code given the device-local file constraint
   (recommended: delete `server/preview/generators/thunderbird.py`,
   `server/preview/generators/plaintext.py`, `server/preview/generators/eml.py` —
   keep `server/preview/generators/paperless.py` since Paperless is server-accessible).

### T3.1 — Consolidate `docker_path_translation.py`
**Files to delete**: `client/sources/base/docker_path_translation.py`
**Canonical**: `core/loseme_core/docker_path_translation.py`
**Change**: Update all imports in `client/` from
`sources.base.docker_path_translation` → `loseme_core.docker_path_translation`.
**Acceptance**: `grep -r "sources.base.docker_path_translation" client/` returns nothing.

### T3.2 — Consolidate `ThunderbirdIndexingScope`/`ThunderbirdDocument`
**Files to delete**: `client/sources/thunderbird/thunderbird_model.py`
**Canonical**: `core/loseme_core/thunderbird_model.py`
**Change**: Update `client/sources/thunderbird/__init__.py` and all importers.
**Acceptance**: `grep -rl "class ThunderbirdIndexingScope" .` returns exactly one file.

### T3.3 — Consolidate `FilesystemIndexingScope`
**Files to delete**: `client/sources/filesystem/filesystem_model.py`
**Canonical**: `core/loseme_core/filesystem_model.py` (after T1.1 fix lands)
**Acceptance**: `grep -rl "class FilesystemIndexingScope" .` returns exactly one file.

### T3.4 — Consolidate preview generators (depends on T3.0 decision #3)
**If server-side previews confirmed dead**:
delete `server/preview/generators/{thunderbird,plaintext,eml}.py` and their registry
entries in `server/preview/generators/__init__.py`.
**Acceptance**: `server/preview/` only generates previews for sources genuinely
reachable from the server (Paperless).

### T3.5 — Retire legacy client (depends on T3.0 decision #2)
**If archiving**: `git mv client/web legacy/client-web`, remove `client` service
from `docker-compose.client.yml`, point it at `client/npm` only.
**Acceptance**: `docker compose -f docker-compose.client.yml config` shows only
the Next.js client building.

---

## Phase 4 — Performance

### T4.1 — Chunker eagerly loads embedding model
**File**: `server/wiring.py`
**Change**:
```python
def build_chunker():
    if CHUNKER_TYPE == "semantic":
        from pipeline.chunking.semantic_chunker import SemanticChunker
        return SemanticChunker(embedder=build_embedding_provider())
    elif CHUNKER_TYPE == "sentence":
        from pipeline.chunking.sentence_chunker import SentenceAwareChunker
        return SentenceAwareChunker()
    from pipeline.chunking.simple_chunker import SimpleTextChunker
    return SimpleTextChunker()
```
**Acceptance**: With `LOSEME_CHUNKER=simple`, server startup time drops measurably
(benchmark before/after with `time uvicorn api.app.main:app &`, wait for `/health` 200).

### T4.2 — Scope-based joins instead of foreign key
**Files**: `server/storage/metadata_db/document_parts.py`
(`get_document_stats_per_source`, `get_stale_parts`),
`server/storage/metadata_db/document_parts.py` (`upsert_document_part`),
new migration `server/storage/metadata_db/migrations/015_add_source_id_fk.py`
**Change**:
1. Migration adds `source_id TEXT` column to `document_parts`, backfills by
   matching `scope_json` to `monitored_sources.scope_json` (best-effort — log
   unmatched rows).
2. `upsert_document_part` accepts and persists `source_id` going forward.
3. Rewrite the two affected queries to `JOIN monitored_sources ms ON ms.id = dp.source_id`.
**Acceptance**: `get_document_stats_per_source()` returns correct counts even when
`scope_json` key ordering differs between two logically-identical scopes (add a
test fixture that constructs this scenario).
**Note**: This is the riskiest ticket in the file — do in isolation, migrate on a
DB copy first, keep the old `scope_json` join path behind a feature flag for one
release in case backfill misses rows.

### T4.3 — Busy-poll indexing loop
**File**: `server/api/app/routes/runs.py` (`run_indexing_process`)
**Decision needed from Fred**: wire up Celery (schema already has
`celery_task_id`, suggesting original intent) vs. a lighter condition-variable
approach. Default recommendation: Celery, since the column already exists and
this is a multi-process deployment (GPU server + Pi client).
**Out of scope until decision made.**

### T4.4 — Missing indexes
**File**: `server/storage/metadata_db/db.py` (`init_db`)
**Change**: Add after table creation:
```sql
CREATE INDEX IF NOT EXISTS idx_document_parts_source_type ON document_parts(source_type);
CREATE INDEX IF NOT EXISTS idx_document_parts_chunker ON document_parts(chunker_name, chunker_version);
CREATE INDEX IF NOT EXISTS idx_document_parts_scope_json ON document_parts(scope_json);
```
**Acceptance**: `EXPLAIN QUERY PLAN SELECT ... WHERE source_type = ?` shows index
usage, not `SCAN document_parts`.

---

## Phase 5 — UX (lowest priority, do last)

### T5.1 — Sanitize untrusted email HTML before `srcdoc`
**Files**: `server/preview/generators/paperless.py` (and whichever email preview
generator survives T3.4), new dependency `bleach` (Python) in `server/pyproject.toml`
**Change**: Sanitize `body_html` server-side before it's returned in the preview
payload — strip `<script>`, event handler attributes, `javascript:` URLs.
**Acceptance**: A crafted email with `<img src=x onerror=alert(1)>` renders with
the attribute stripped in the preview response.

### T5.2 — Standardize loading/error/empty states
**Files**: legacy views under `client/web/static/views/` (only if T3.0 decision
#2 keeps the legacy client — otherwise skip, Next.js client already uses
`client/npm/web-next/components/ui/States.tsx` consistently)
**Out of scope if legacy client is archived.**

---

## Execution notes for the implementing agent

- Work phase-by-phase, ticket-by-ticket. Do not start a ticket whose "Blocked by" or
  "Decision needed" is unresolved — flag it back to Fred instead of guessing.
- Every ticket should land as its own commit/PR with the acceptance criteria copy-pasted
  into the PR description and marked pass/fail.
- Do not combine Phase 3 (deletions) with Phase 1/2 (bug fixes) in the same PR —
  if a Phase 3 deletion is reverted, it shouldn't take a security fix down with it.
- After each phase, re-run `tests/test_queue.py` (T0.1) and confirm no regression.
