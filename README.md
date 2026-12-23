# LoseMe — Local Semantic Memory

> Privacy-preserving semantic search over your personal files. Runs entirely on your own hardware.

---

## What It Does

LoseMe lets you search documents, emails, and notes by **meaning** rather than filename or keyword. It builds a semantic index on top of your existing files — originals stay where they are and can be opened directly from search results.

All processing (embedding, indexing, search) happens on your machine. Nothing is sent to external services.

---

## Architecture

```
Filesystem / Thunderbird
        │
        ▼
   [Client Container]
   Extraction → Queue → API
        │
        ▼
   [Server Container]
   Chunking → Embedding → Qdrant (vector DB)
                       → SQLite (metadata)
        │
        ▼
   Search API → Web UI / CLI
```

The system is split into two independent stacks:

| Component | Role |
|-----------|------|
| **Server** | FastAPI + Qdrant + SQLite. Keeps the queue of document parts and runs search; embeds only search queries, on its CPU. Needs no GPU. |
| **Embedding worker** | Chunks and embeds queued document parts, ideally on a machine with an NVIDIA GPU that may run only now and then (see *3. GPU Embedding Worker*). |
| **Client** | Web frontend + CLI. Runs on any device that can reach the server. Reads local files, talks to server for indexing and search. |
| **Core** | Shared Python package (`loseme-core`) with models, IDs, and config. Installed into both containers. |

### Key Design Decisions

**Local-first.** No cloud API calls during indexing or search.

**Stable, deterministic IDs.** The deduplication strategy relies entirely on IDs being reproducible:

| ID | Inputs |
|----|--------|
| `source_instance_id` | `source_type` + `device_id` + `source_path` |
| `logical_document_part_id` | `source_instance_id` + `unit_locator` |
| `chunk_id` | `document_part_id` + `checksum` + chunk index |

A change to any input produces a new ID, triggering re-indexing and stale vector cleanup.

**Multi-device awareness.** The same file on two devices gets separate embeddings, tracked by `device_id`. This prevents duplicates without requiring a shared filesystem.

**Resumable indexing.** Runs have a status (`running → completed / interrupted / failed`) plus an `is_discovering` flag that is cleared once file discovery has finished; a run only completes after discovery has stopped and none of its queued parts is pending or leased. Interrupted runs resume without reprocessing already-indexed documents.

**Leased embedding queue.** The server does not embed documents itself: queued document parts wait until an embedding worker leases them, and no part is embedded twice. Parts already indexed unchanged are skipped when they are queued, so a rescan of an unchanged source completes without a worker. A worker leases a batch with `POST /embedding/claim` and sends chunks and vectors back with `POST /embedding/results`; both require the server's embedding model and chunker. A lease that expires returns the part to the queue; after three expired leases the part is marked failed. `GET /embedding/status` reports how many parts wait, are being embedded, are held by stopped runs or failed, and when a worker last asked for work. Requirements: `develop/specs/embedding-queue.md`.

**Skip-on-reingest.** A document part is skipped if its checksum and extractor name/version are unchanged since the last run, unless the run was started with forced re-processing.

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| API | FastAPI |
| Vector DB | Qdrant |
| Metadata / Runs | SQLite |
| Embedding (default) | `sentence-transformers/all-MiniLM-L6-v2` |
| Embedding (optional) | BGE-M3 (hybrid dense + sparse + ColBERT), Nomic |
| Chunking | Simple sliding-window, Sentence-aware, Semantic (embedding-based) |
| LLM Answer (Web UI) | Ollama (local, streaming) |
| Deployment | Docker / Docker Compose |
| Language | Python 3.11+ |

---

## Project Structure

```
.
├── core/                   # Shared Python package (loseme-core)
│   └── loseme_core/        # IDs, models, config, scope definitions, path translation
│
├── server/                 # Server container
│   ├── api/app/            # FastAPI app, routes
│   ├── pipeline/
│   │   ├── chunking/       # SimpleTextChunker, SentenceAwareChunker, SemanticChunker
│   │   └── embeddings/     # SentenceTransformer, Nomic, BGE-M3, Dummy
│   ├── storage/
│   │   ├── metadata_db/    # SQLite: runs, document parts, migrations
│   │   └── vector_db/      # Qdrant store, in-memory store (for tests)
│   ├── preview/            # Server-side preview generators
│   └── worker/             # Embedding worker for the GPU machine (python -m worker)
│
├── client/                 # Client container
│   ├── cli/                # Typer CLI (ingest, sources, search)
│   ├── extractors/         # PDF, plaintext, HTML, EML, Thunderbird, Python extractors
│   ├── sources/
│   │   ├── filesystem/     # FilesystemIngestionSource
│   │   └── thunderbird/    # ThunderbirdIngestionSource
│   ├── preview/            # Client-side preview generators
│   └── web/                # Web frontend (vanilla JS, no framework)
│       └── static/
│           ├── app.js      # Router, API client, theme
│           ├── views/      # Dashboard, Search, Runs, Storage tab logic
│           ├── previews/   # PDF, email, plaintext renderers
│           └── styles/     # CSS (base, layout, components, search, runs, animations)
│
└── tests/                  # Test suite
```

---

## Quick Start

### Prerequisites

- Docker and Docker Compose
- For the embedding worker: a machine with an NVIDIA GPU and the NVIDIA
  container runtime. The server itself needs no GPU.

---

### 1. Server Setup

```bash
cp .env.server.example .env.server
# Edit .env.server — set LOSEME_DEVICE_ID at minimum

docker compose -f docker-compose.server.yml build
docker compose -f docker-compose.server.yml up -d
```

The server exposes the API on port `8000` and Qdrant on port `6333`.

**Versions.** All parts share the version in the root `VERSION` and report
the git commit their image was built from; pass it when building, otherwise
the images report `unknown`:

```bash
LOSEME_COMMIT=$(git rev-parse --short HEAD) docker compose -f docker-compose.server.yml build
curl localhost:8000/version   # {"version": "0.12", "commit": "…", "protocol": 1}
```

Server, worker and web client also share a protocol number: the server
refuses embedding requests from a worker with another protocol (HTTP 409),
and the worker logs both versions and retries every 5 minutes. The web
client shows its own and the server's version in the header and warns when
the protocols differ. Pass `LOSEME_COMMIT` to the worker and client builds
too. Requirements:
`develop/specs/versions.md`.

**`.env.server` variables:**

| Variable | Description | Default |
|----------|-------------|---------|
| `LOSEME_DEVICE_ID` | Unique name for this machine | `server` |
| `QDRANT_URL` | Qdrant instance URL | `http://qdrant:6333` |
| `LOSEME_EMBEDDING_MODEL` | Embedding model to use | `sentence-transformer:all-MiniLM-L6-v2` |
| `LOSEME_CHUNKER` | Chunker type: `simple`, `sentence`, `semantic` | `simple` |
| `LOSEME_VECTOR_STORAGE` | Vector store: `qdrant`, `qdrant-hybrid` or `qdrant-dense-sparse` (BGE-M3), `in-memory` (tests) | `qdrant` |
| `LOSEME_USE_CUDA` | Ignored by the server container, which runs on the CPU (Compose sets `false`) | `false` |
| `LOSEME_API_KEY` | Optional API key for auth | *(empty = disabled)* |

---

### 2. Client Setup

```bash
cp .env.client.example .env.client
# Edit .env.client — set LOSEME_HOST_ROOT and LOSEME_API_URL

docker compose -f docker-compose.client.yml build
docker compose -f docker-compose.client.yml up -d
```

The client exposes the web UI on port `3000`.

**`.env.client` variables:**

| Variable | Description |
|----------|-------------|
| `LOSEME_HOST_ROOT` | Host path mounted as `/mnt/userdata` inside the container (your files live here) |
| `LOSEME_CONTAINER_ROOT` | Container path for the mount (usually `/mnt/userdata`) |
| `LOSEME_API_URL` | URL of the server API |
| `LOSEME_CLIENT_URL` | URL the web UI is reachable at (default `http://localhost:3000`) |
| `LOSEME_DEVICE_ID` | Unique name for this client device |
| `LOSEME_API_KEY` | Must match server key if auth is enabled |
| `LOSEME_INGEST_SIDECAR_URL` | URL of the ingest sidecar service (default: `http://ingest-sidecar:3000`) | Handles filesystem and Thunderbird ingestion via the legacy Python client |

---

### 3. GPU Embedding Worker

Documents are indexed only while a worker runs: until then a scan's new or
changed parts wait in the queue and the run stays *running*. The worker runs on a machine with an NVIDIA GPU that may be switched on only
now and then. While it runs it claims waiting document parts from the server,
chunks and embeds them, and sends chunks and vectors back
(`POST /embedding/claim`, `POST /embedding/results`). It keeps no state
besides the downloaded model files and never accesses the server's
databases; stopping it at any time loses nothing, because parts it had
claimed return to the queue when their lease expires.

```bash
cp .env.worker.example .env.worker
# Edit .env.worker — set LOSEME_API_URL and LOSEME_API_KEY

docker compose -f docker-compose.worker.yml up -d --build
docker compose -f docker-compose.worker.yml logs -f worker   # "Submitted part …" per embedded part
```

The worker is its own Compose project (`loseme-worker`), so it can run from
the same checkout as the server without touching the server's containers.
Its first start downloads the embedding model into its own cache volume.
`docker-compose.worker.yml` requires the NVIDIA runtime. Running the worker
on a machine without a GPU (slow, with `LOSEME_USE_CUDA=false`) needs a copy
of it without `runtime: nvidia` and the GPU reservation; none is provided yet.

**`.env.worker` variables:**

| Variable | Description | Default |
|----------|-------------|---------|
| `LOSEME_API_URL` | URL of the server API; `http://host.docker.internal:8000` for a server on the same machine | `http://localhost:8000` |
| `LOSEME_API_KEY` | The server's API key | *(empty)* |
| `LOSEME_EMBEDDING_MODEL` | Must equal the server's | `sentence-transformer:all-MiniLM-L6-v2` |
| `LOSEME_CHUNKER` | Must equal the server's | `simple` |
| `LOSEME_USE_CUDA` | Run BGE-M3 on the GPU | `false` |
| `LOSEME_WORKER_BATCH_SIZE` | Parts per claim (1–256) | `16` |
| `LOSEME_WORKER_LEASE_SECONDS` | Lease per claim (30–3600) | `600` |
| `LOSEME_WORKER_POLL_SECONDS` | Wait when the queue is empty | `30` |

If the model or chunker differs from the server's, the server refuses the
worker (HTTP 409); the worker logs both settings and tries again every
5 minutes. While the server is unreachable it retries with waits growing up
to 5 minutes. Defaults in the table are those of the code; `.env.worker.example`
sets the values for BGE-M3 with the semantic chunker.

---

## Releasing and Deploying to the NAS

The production server runs on the always-on NAS; development and the GPU
worker stay on MasterMind (decision `NO-TICKET.nas-deployment`). Images are
built and tested on MasterMind, tagged `<VERSION>-<commit>` (e.g.
`0.12-4d56f41`) and pushed to the Gitea container registry; the NAS only
pulls and runs them. Requirements: `develop/specs/deployment.md`.

| Machine | Runs | Images |
|---|---|---|
| MasterMind | development stack, GPU worker, `scripts/release`, `scripts/deploy` | builds all four; the worker is tagged locally and never pushed |
| NAS (Docker in the OpenMediaVault VM) | server, Qdrant, web client, ingest sidecar | pulls server, web client and ingest sidecar from the registry, Qdrant from Docker Hub |

### One-time setup

**1. Registry login (both machines).** Gitea's container registry lives at
the Gitea host (images like `<gitea host>/<owner>/loseme-server`). Create a
Gitea access token with the *package* scope (read and write on MasterMind,
read on the NAS) and log in once on each machine:

```bash
docker login <gitea host>     # your Gitea user name, the token as password
```

Docker accepts only HTTPS registries unless the host is listed under
`insecure-registries` in `/etc/docker/daemon.json`.

**2. SSH from MasterMind to the NAS's Docker host.** A deploy runs one
script on the NAS over SSH, as a user that may run Docker there:

```bash
# on MasterMind
ssh-keygen -t ed25519                 # if there is no key yet
ssh-copy-id <user>@<omv-vm-address>
# add to ~/.ssh/config:
#   Host nas
#     HostName <omv-vm-address>
#     User <user>

# on the NAS (OpenMediaVault VM)
sudo usermod -aG docker,_ssh <user>   # _ssh: OpenMediaVault allows SSH only to its members; log in again afterwards

# check from MasterMind
ssh nas docker ps
```

**3. Directory on the NAS.** Holds the Compose files and the helper script
(copied by every deploy) and the env files; backups go to `backups/` in it
or to `LOSEME_BACKUP_DIR` (about 1 GB each, 5 kept). On OpenMediaVault, put
both on data disks (`/srv/dev-disk-by-…`) and create them as root, owned by
the deploy user (OMV creates users without a home directory: create
`/home/<user>` too, owned by the user, before `ssh-copy-id`):

```bash
ssh nas mkdir -p /srv/loseme/backups
scp .env.server nas:/srv/loseme/.env.server     # MasterMind's, so model, chunker and key match the worker
scp .env.server.example nas:/srv/loseme/.env.server   # or the template, on a fresh setup
scp .env.client.example nas:/srv/loseme/.env.client
ssh nas      # then create /srv/loseme/.env and edit the two env files there
```

`/srv/loseme/.env` (read by Compose itself):

| Variable | Value |
|---|---|
| `COMPOSE_PROJECT_NAME` | `loseme`, so the volume names do not depend on the directory |
| `LOSEME_REGISTRY` | the registry prefix ending in a slash, as in `.env.deploy` |
| `LOSEME_TAG` | written by every deploy; leave it out at first |
| `LOSEME_HOST_ROOT` | the NAS folder with the files to index (mounted at `/mnt/userdata`) |
| `LOSEME_BACKUP_DIR` | where backups go, e.g. a folder on a backup disk; default `backups/` in this directory |
| `LOSEME_CLIENT_PORT`, `LOSEME_SIDECAR_PORT` | host ports of the web client and the ingest sidecar if 3000 or 3001 are taken; default 3000 and 3001 |

In `.env.server` set at least `LOSEME_API_KEY`, `LOSEME_DEVICE_ID`, and
`LOSEME_EMBEDDING_MODEL` and `LOSEME_CHUNKER` equal to the worker's;
`LOSEME_LLM_URL` should point at Ollama on MasterMind. In `.env.client` set
`LOSEME_API_URL` to the NAS server (`http://<nas>:8000`), the same
`LOSEME_API_KEY`, and `LOSEME_HOST_ROOT`. These files hold secrets and stay
on the NAS.

**4. `.env.deploy` on MasterMind** (git-ignored):

```bash
cp .env.deploy.example .env.deploy
```

| Variable | Description |
|---|---|
| `LOSEME_REGISTRY` | registry prefix ending in a slash: `<gitea host>/<owner>/` |
| `LOSEME_NAS_SSH` | SSH host alias of the NAS (`nas` above) |
| `LOSEME_NAS_DIR` | the directory from step 3 (`/srv/loseme`) |
| `LOSEME_NAS_URL` | the NAS server's URL for the version check (`http://<nas>:8000`) |

### Releasing

Commit everything, then on MasterMind:

```bash
scripts/release        # last line: the tag, e.g. 0.12-4d56f41
```

It refuses to run with uncommitted or untracked files (the commit in the tag
must describe the image), builds the server, web client, ingest sidecar and
worker images with `LOSEME_COMMIT` and `LOSEME_TAG`, and pushes all but the
worker. A release deploys nothing. `VERSION` is bumped when a change is
completed (`develop/WORKFLOW.md`); releases in between differ by commit.

To run the released worker on MasterMind:

```bash
LOSEME_TAG=0.12-4d56f41 docker compose -f docker-compose.worker.yml up -d
```

The development stack on MasterMind keeps building and running `:latest`
(`docker compose -f … up -d --build` without `LOSEME_TAG`).

### Deploying

```bash
scripts/deploy nas                 # the tag of the current checkout
scripts/deploy nas 0.12-4d56f41    # a specific tag
```

The deploy stops before changing anything if the registry lacks the tag.
Otherwise, on the NAS, it pulls the images, stops the stack (about a minute
of downtime), backs up the `metadata` and `qdrant_data` volumes to
`<backup dir>/<UTC time>-<running tag>.tar.gz` (the 5 newest are kept), writes the
tag into `.env`, starts the stack and waits up to 5 minutes until
`GET /version` reports the tag's version and commit. If it does not, it
shows the server's last log lines and the rollback command, and fails; it
never rolls back on its own. Database migrations run when the new server
starts.

What runs where:

```bash
curl -s http://<nas>:8000/version      # version, commit and protocol on the NAS
ssh nas ls <backup dir>                # backups, named after the tag that was running
```

### Rolling back

```bash
scripts/deploy nas 0.12-4d56f41              # images only; the data stays
scripts/deploy nas 0.12-4d56f41 --restore    # also the data from before the newer version
```

Deploying an earlier tag switches the images back. If the newer version
migrated the database (see [Migrations](#migrations)), the older server may
not read it: add `--restore`, which unpacks the newest backup taken while
that tag was running. Whatever was indexed since that backup is lost. A
rollback makes a backup first, like every deploy, so it can be undone too.

### Housekeeping

- Old tags in the registry: Gitea's package cleanup rules (user or
  organization settings, *Packages*), e.g. keep the 10 newest versions.
- Old images on the NAS: `ssh nas docker image prune -a --filter until=720h`
  removes images unused for 30 days; keep those of tags you may roll back to.
- Build cache on MasterMind: `docker builder prune`.
- Backups beyond the 5 newest are deleted by the deploy itself.

---

## CLI Usage

The CLI runs inside the client container (or locally with `poetry run python -m client.cli.main`).

### Indexing

**Add a source and index a local directory:**
```bash
python -m client.cli.main sources add filesystem /path/to/documents
python -m client.cli.main sources scan <source-id>
```

**Index directly (one-shot, no persistent source):**
```bash
python -m client.cli.main ingest filesystem /path/to/documents
python -m client.cli.main ingest filesystem /path/to/docs --recursive --include-pattern "*.md" --include-pattern "*.txt"
python -m client.cli.main ingest filesystem /path/to/docs --exclude-pattern "*.log" --exclude-pattern "tmp/*"
```

**Index a Thunderbird mailbox:**
```bash
python -m client.cli.main ingest thunderbird /path/to/Inbox
python -m client.cli.main ingest thunderbird /path/to/Inbox --ignore-from "*@spam.com"
```

### Search

```bash
python -m client.cli.main search "machine learning gradient descent"
python -m client.cli.main search "project meeting notes" --top-k 20
python -m client.cli.main search "invoice from acme" --interactive   # opens selected file
```

### Source Management

```bash
# List all monitored sources
python -m client.cli.main sources list

# Add sources
python -m client.cli.main sources add filesystem /data/documents
python -m client.cli.main sources add thunderbird /data/mail/Inbox

# Rescan all sources
python -m client.cli.main sources scan-all

# Scan a specific source
python -m client.cli.main sources scan <source-id>
```

---

## Web UI

Open `http://localhost:3000` in your browser, or `http://<client-host>:3000`
from another device of your network; plain HTTP is enough.

### Dashboard Tab

Overview of indexed content: total document parts, chunks, source instances, and devices. Lists all monitored sources in a collapsible tree grouped by path prefix.

Each source card shows:
- Source type (filesystem / thunderbird)
- File path / locator
- Document count
- Last ingested timestamp
- **Scan** button (triggers re-indexing from the browser)
- **Delete** button (removes source and all its vectors)

### Search Tab

Three-column layout:

| Column | Contents |
|--------|----------|
| **Left** | Ranked result cards with relevance score bars. Click to open the document. |
| **Centre** | Document viewer. Renders plaintext, markdown, PDFs, and emails inline. Highlights the matching chunk. |
| **Right** | LLM-synthesised answer streamed from a local Ollama instance, with source citations. |

The search bar at the bottom supports configurable `Top K`. The model selector populates from your local Ollama instance automatically.

The browser calls Ollama directly at the server API's host on port `11434` (the API URL with `:8000` replaced by `:11434`). Ollama must therefore run on the server machine, be reachable from the browser, and allow the web UI's origin (e.g. `OLLAMA_HOST=0.0.0.0 OLLAMA_ORIGINS=http://<client-host>:3000`).

**Supported file previews:** `.txt`, `.md`, `.rst`, `.py`, `.js`, `.ts`, `.css`, `.html`, `.htm`, `.json`, `.yaml`, `.yml`, `.toml`, `.ini`, `.sh`, `.bash`, `.pdf`, `.eml`, Thunderbird emails.

### Runs Tab

Full visibility into indexing run history. Filter by status or source type, group by either. Each run card shows:
- Run ID and status (with live pulse animation for running jobs)
- Discovered vs indexed document count with progress bar
- Stop / Resume / Delete actions

### Storage Tab

Chunk-level statistics: total document parts, total chunks, chunker version breakdown, and histograms of chunk size distribution and chunks-per-document distribution. Filterable by chunker.

---

## Embedding Models

Configure via `LOSEME_EMBEDDING_MODEL` in `.env.server`.

| Value | Model | Notes |
|-------|-------|-------|
| `sentence-transformer:all-MiniLM-L6-v2` | MiniLM | Default, fast, CPU-friendly |
| `sentence-transformer:all-mpnet-base-v2` | MPNet | Better quality, slower |
| `nomic-ai/nomic-embed-text-v1` | Nomic | Good quality, requires `trust_remote_code` |
| `bge-m3` | BGE-M3 | Best quality, hybrid search (dense + sparse, optionally ColBERT), GPU recommended |

BGE-M3 requires one of two vector storage modes:

| `LOSEME_VECTOR_STORAGE` | Collection | Search |
|---|---|---|
| `qdrant-hybrid` | `chunks` | Weighted RRF of dense and sparse, reranked with stored ColBERT vectors (about 1 MB per chunk) |
| `qdrant-dense-sparse` | `chunks_dense_sparse` | Weighted RRF of dense (exact search) and sparse, no per-token vectors (a few kB per chunk) |

In every mode a search returns at most one chunk per document part: the best-ranked one, from a pool of 5 × `top_k` chunks.

Measured on an index of 85k chunks, `qdrant-dense-sparse` takes 1.2 GB instead of 111 GB, at a small quality cost on the evaluation set (hit@10 0.667 instead of 0.733).

### Moving from `qdrant-hybrid` to `qdrant-dense-sparse`

The existing dense and sparse vectors are copied; nothing is re-embedded and `chunks` stays as it is. Stop the server (or make sure nothing is indexing), then:

```bash
docker compose -f docker-compose.server.yml stop server
docker compose -f docker-compose.server.yml run --rm server python -m scripts.migrate_dense_sparse
```

- The command prints the point count of both collections at the end; they should match.
- If it is interrupted, run it again with `--resume` to continue after the last completed batch. Without `--resume` it starts over, which is safe: points are written by ID, so nothing is duplicated.
- Then set `LOSEME_VECTOR_STORAGE=qdrant-dense-sparse` in `.env.server` and start the server.

To switch back, set `qdrant-hybrid` again. Chunks indexed after the switch exist only in `chunks_dense_sparse`, so they are missing from `chunks`; if you switch back for good, re-index those sources (for example a forced rescan).

---

## Chunking Strategies

Configure via `LOSEME_CHUNKER` in `.env.server`.

| Value | Class | Description |
|-------|-------|-------------|
| `simple` | `SimpleTextChunker` | Fixed-size sliding window with overlap. Fast, no ML dependency. |
| `sentence` | `SentenceAwareChunker` | Splits on sentence boundaries. Never cuts mid-sentence. |
| `semantic` | `SemanticChunker` | Merges adjacent paragraphs by embedding similarity. Best quality, slowest. |

---

## Migrations

Both SQLite (metadata) and Qdrant (vector payloads) have a migration system that runs automatically on startup.

- **SQLite migrations:** `server/storage/metadata_db/migrations/` — numbered `.sql` or `.py` files.
- **Vector migrations:** `server/storage/vector_db/migrations/` — numbered `.py` files that receive `(conn, qdrant_client, collection_name)`.

Completed migrations are recorded in `schema_migrations` and `vector_migrations` tables and never re-run.

---

## API Authentication

Set `LOSEME_API_KEY` on the server. All requests must include:

```
X-API-Key: <your-key>
```

Exempt paths (no key required): `/`, `/health`, `/version`, `/docs`, `/redoc`, `/openapi.json`.

### Keeping secrets out of git

`.env.server` and `.env.client` hold the real key and are git-ignored; only the `*.example` templates are tracked.

`.env.server` used to be tracked: pulling the commit that untracked it (`69f1c5f`) deletes the file from older checkouts. Restore it with `git show 69f1c5f^:.env.server > .env.server`, then replace its `LOSEME_API_KEY` with the current key (the old one was leaked). Enable the pre-commit hook once per clone:

```bash
git config core.hooksPath .githooks
```

It runs `scripts/check_secrets.sh`, which blocks commits that add env files (even with `git add -f`) or hard-coded `*API_KEY`/`*TOKEN`/`*SECRET`/`*PASSWORD` values. The `secret-check` step in `.drone.yml` runs the same check on every build.

---

## Testing

The test suite runs without a live Qdrant instance. An `InMemoryVectorStore` and `DummyEmbeddingProvider` are injected automatically.

```bash
poetry run pytest
```

| File | Coverage |
|------|----------|
| `test_ids.py` | ID determinism — foundation of deduplication |
| `test_ingest_skip_logic.py` | Skip unchanged docs; reprocess on change |
| `test_chunkers.py` | `SimpleTextChunker`, `SentenceAwareChunker`, `SemanticChunker` contracts |
| `test_api_integration.py` | All FastAPI routes via `TestClient` (no Qdrant, no GPU) |
| `test_metadata_db.py` | SQLite schema: runs, document parts, queue, monitored sources |
| `test_vector_store.py` | `InMemoryVectorStore`: add, search, remove, clear |
| `test_embeddings.py` | Embedding provider contracts via `DummyEmbeddingProvider` |
| `test_extractors.py` | Plaintext, HTML, Python, PDF, EML extractors + registry |
| `test_document_models.py` | Pydantic validation of core domain models |
| `test_scope_models.py` | Indexing scope serialization round-trips and locator stability |
| `test_preview.py` | Preview registry and generators |
| `test_docker_path_translation.py` | Host ↔ container path translation |
| `test_cache.py` | `TTLCache` set/get, expiry, invalidation |
| `test_paperless_filters.py` | Paperless document selection: whitelist, OR across tags, correspondents and document types |

See [`tests/README.md`](tests/README.md) for running subsets and on CI.

---

## Maintenance Scripts

Run these inside the server container with `docker compose -f docker-compose.server.yml exec server python -m <module>`:

| Module | Purpose |
|--------|---------|
| `scripts.inspect_chunks` | Print chunk size stats and generate distribution plots |
| `api.app.audit_orphan_chunks` | Find and optionally delete Qdrant points with no matching SQLite record (`--delete`, `--dry-run`) |
| `api.app.repair_chunker_migration` | Fix rows where chunker metadata is stale after a mid-run upgrade (`--dry-run`, `--limit N`, `--part-id <id>`) |
| `scripts.migrate_dense_sparse` | Copy dense and sparse vectors from `chunks` to `chunks_dense_sparse` without re-embedding (`--resume`, `--batch-size`); see [Moving from `qdrant-hybrid` to `qdrant-dense-sparse`](#moving-from-qdrant-hybrid-to-qdrant-dense-sparse) |
| `scripts.eval_search` | Measure search quality (hit@1/5/10, MRR@10) and latency on an evaluation set (`--set`, `--k`, `--cpu-only`, `--output`, `--compare`) |
| `scripts.eval_variants` | Experiment: compare search variants (fusion weights, DBSF, pool size, per-document dedup, cross-encoder rerank) on the eval set in one run (`--cpu-only`, `--rerankers`, `--rerank-pools`, `--rerank-max-length`, `--int8`, `--only`, `--output`) |

### Search evaluation

`scripts.eval_search` runs every query of an evaluation set through the same search path as `POST /search` (without writing search history) and reports hit rate, MRR and latency. Write your set as `eval/search_eval.local.json` (git-ignored; format in `eval/search_eval.example.json`): each query lists `expected` fragments of the source paths it should find, e.g. part of a file path or an email's Message-ID.

The `eval/` directory is not part of the image, so mount it and pass the commit under test:

```bash
docker compose -f docker-compose.server.yml build server
docker compose -f docker-compose.server.yml run --rm \
  -v "$PWD/eval:/app/eval" -e LOSEME_GIT_COMMIT="$(git rev-parse --short HEAD)" \
  server python -m scripts.eval_search --cpu-only
```

- `--cpu-only` hides all GPUs before any model loads (latency as on a server without GPU); omit it to measure with the GPU.
- Reports are written to `eval/reports/<timestamp>-<device>.json` (git-ignored, they list result paths) unless `--output` is given.
- `--compare eval/reports/<old>.json` prints the differences to an earlier report and the queries that gained or lost a hit in the top 10.

---

## Development

Changes follow a spec-driven workflow: living specs, change specs and design
decisions live in `develop/` (see [`develop/WORKFLOW.md`](develop/WORKFLOW.md);
roadmap in [`develop/ROADMAP.md`](develop/ROADMAP.md)). Agent instructions are
in `AGENTS.md`.

---

## License

Licensed under the [GNU AGPLv3](https://www.gnu.org/licenses/agpl-3.0.en.html).
