---
ticket: NO-TICKET
title: Three-tier split between server and GPU machine
status: accepted
supersedes: []
superseded_by:
yields: [NO-TICKET.embedding-leases, NO-TICKET.gpu-embedding-worker, NO-TICKET.cpu-query-server, NO-TICKET.pending-embedding-status]
created: 2026-12-06
decided: 2026-12-06
---

# Three-tier split between server and GPU machine

## Context
LoSeMe should run on three tiers (`develop/VISION.md`, user, 2026-12-06):
clients (laptop, phone) only view, search and add documents; an always-on
server owns the databases, embeds only search queries and holds new
documents; a GPU machine is switched on occasionally and embeds the backlog
in bulk. The server is now an amd64 Ryzen without a dedicated GPU (it used
to be a Raspberry Pi) (user, 2026-12-06).

How it works today (code on `feature/search-history`):
- Clients discover and extract documents themselves and send the extracted
  text to the server, which stores it in the SQLite table
  `document_parts_queue` (including a `text` column), tied to an indexing
  run. The server therefore already holds pending documents.
- One server process (`server/api/app/routes/runs.py`,
  `run_indexing_process`) takes queue rows one by one and calls
  `ingest_document_part`: skip check, chunking, `embed_document` per chunk,
  `store.add` to Qdrant, then marks the part processed. A run completes when
  discovery has stopped and its queue is empty.
- Search embeds the query with the same embedding provider in the server
  process (`embed_query`), so query and document vectors share one model.
  BGE-M3 (dense + sparse + ColBERT) is used with `qdrant-hybrid`.
- The semantic chunker itself needs the embedding model; the simple and
  sentence chunkers do not.
- The server container is declared with `runtime: nvidia` and a GPU
  reservation; Qdrant runs next to it.
- LLM answers already go to a configurable, possibly separate machine
  (`LOSEME_LLM_URL`).
- Known queue bugs (legacy T1.3: two workers can claim the same row;
  busy-poll loop T4.3) matter for any design with a separate worker.
- Server and GPU machine are on the same home LAN and can reach each other
  in both directions (user, 2026-12-06).
- The vector database has grown to hundreds of gigabytes very quickly
  (user, 2026-12-06). The hybrid collection stores ColBERT as unquantized
  1024-dimensional float vectors per token (`qdrant_store_hybrid.py`),
  roughly 2 MB per 500-token chunk, which explains the growth. Any option
  that embeds on the GPU machine moves exactly this data over the LAN, so
  payload size follows from the model choice, which is decided separately.

## Criteria
- MUST: search keeps working while the GPU machine is off; the server embeds queries on its CPU with the same model and version as the stored document vectors
- MUST: documents added while the GPU machine is off are kept on the server and indexed automatically once it is available, without the adding client being online
- MUST: document content never leaves the user's own machines
- MUST: an embedding batch interrupted by switching the GPU machine off loses no documents and is resumed later
- SHOULD: the GPU machine holds no persistent state; it can be reinstalled without losing anything
- SHOULD: reuse the existing queue, runs and skip logic rather than a new pipeline
- SHOULD: clients can see how many documents are waiting for embedding
- SHOULD: low implementation effort
- SHOULD: independent of the embedding model; server and GPU machine detect and refuse a model or chunker mismatch
- COULD: the server embeds small backlogs on its CPU when the GPU machine stays off for long
- COULD: the server wakes the GPU machine (Wake-on-LAN) when the backlog grows
- WON'T: several GPU workers or rented cloud GPUs
- WON'T: change how clients discover and extract documents

## Options

### A: GPU worker pulls leased batches over the server API
A slim worker container on the GPU machine (chunker + embedding model, no
database) polls the server while it is running: `POST /embedding/claim`
leases a batch of pending queue rows (text included) for a limited time,
the worker chunks and embeds them and returns chunks plus vectors with
`POST /embedding/results`; the server writes them to Qdrant, marks the parts
processed and removes them from the queue. Leases that expire (GPU switched
off mid-batch) put the rows back to pending. The server loads the same
model on CPU for `embed_query` only and no longer embeds documents itself.

**Pros:**
- GPU machine is stateless: start the container, it drains the backlog, switch it off
- only the GPU machine needs to know the server's address; the server never has to detect whether the GPU is up
- leases give resumability and fix the double-claim bug (T1.3) as part of the design
- the server stays the single owner of SQLite and Qdrant
- the pending count is a simple query, so clients can show it

**Cons:**
- new API surface (claim, results, maybe heartbeat) and a new worker image: medium effort
- vectors travel over the LAN; BGE-M3 ColBERT multi-vectors are large per chunk (batching and compression may be needed)
- run semantics change: a run is "queued" when discovery ends and "completed" only when the worker has embedded everything
- server and worker must agree on model and chunker versions (checked at claim time)

### B: Server pushes chunks to a remote embedding service
The server keeps its run loop, but chunking and embedding move behind a
remote HTTP call to a service on the GPU machine (own small FastAPI around
the existing chunkers and providers, since off-the-shelf servers rarely
return BGE-M3 sparse and ColBERT vectors): the server sends a document
part's text and receives chunks with vectors. Before each batch the loop checks the
service's health; if it is down, the run pauses and retries later. Query
embedding stays local on CPU.

**Pros:**
- smallest change to the pipeline: one new provider class plus a pause-and-retry in the run loop
- GPU service is stateless
- reuses queue, runs and skip logic unchanged

**Cons:**
- the server must reach the GPU machine and poll its availability
- runs sit in "running" for days while the GPU machine is off, which hides real failures
- still one process doing chunk-by-chunk round trips unless batching is added; busy-poll loop (T4.3) remains
- an interrupted batch relies on the run loop's resume behavior, which has known bugs (T1.3, T1.5)

**Rejected:** keeps the buggy single in-process loop and makes GPU availability the server's problem; runs paused for days look like stuck runs.

### C: GPU worker writes directly to the server's databases
The GPU machine runs the existing ingestion code with `QDRANT_URL` pointing
at the server's Qdrant and access to the metadata database, so it processes
the queue exactly like the server does today.

**Pros:**
- almost no new code for the embedding path

**Cons:**
- SQLite cannot safely be shared over the network; this would force a move to a server database such as PostgreSQL
- the GPU machine needs the full server code and database credentials and is no longer stateless
- two writers on the same tables reopen the queue race conditions

**Rejected:** requires replacing SQLite with a networked database first and makes the GPU machine stateful, against the stateless SHOULD.

### D: Embed everything on the server's CPU (defer the split)
Run the current server unchanged on the Ryzen without a GPU
(`LOSEME_USE_CUDA=false`, remove the GPU reservation), possibly with a
smaller embedding model. The GPU machine is not used for embedding.

**Pros:**
- no architecture work at all; only Compose and configuration changes
- one machine, nothing to switch on

**Cons:**
- bulk embedding with BGE-M3 on CPU is much slower; whether it is acceptable depends on backlog size and measured throughput
- a smaller model lowers search quality for every query
- does not move toward the vision; the split would still be needed later

**Rejected:** leaves the GPU machine unused and only postpones the split; a CPU path survives as the COULD fallback inside A.

## Evaluation
MUSTs: A passes all four (leases make an interrupted batch return to
pending). B passes only once the run loop's resume bugs (T1.3, T1.5) are
fixed, and a run paused for days is indistinguishable from a stuck one.
C passes in principle but only after replacing SQLite with a networked
database, which is a project of its own. D passes the MUSTs but leaves
the GPU machine unused, so bulk embedding speed depends entirely on the
Ryzen's CPU.

| Criterion | A: worker pulls | B: server pushes | C: shared databases | D: CPU only |
|---|---|---|---|---|
| SHOULD stateless GPU machine | yes | yes | no: needs DB access and full server code | n/a |
| SHOULD reuse queue, runs, skip logic | queue and skip logic reused; run completion redefined | fully reused | reused, but two writers | fully reused |
| SHOULD pending count visible | yes, a query on leased/pending rows | yes, queue length | yes | yes |
| SHOULD low effort | medium: claim/results API + worker image | low to medium: remote provider + pause logic | high: database migration | very low |
| SHOULD model-independent, mismatch detected | yes: model and chunker versions checked at claim | yes: checked per call | partly: same code, no handshake | yes |
| COULD CPU fallback | easy: the server can run the same worker loop on CPU | possible: switch provider when service is down | n/a | is the design |
| COULD Wake-on-LAN | independent of the option | independent | independent | n/a |

Trade-off: B is cheaper to build but keeps the single in-process loop with
its known bugs and makes availability the server's problem; A costs a small
API and a worker image but turns the GPU machine into a disposable consumer
that drains the backlog whenever it runs, and its lease model is the fix
the queue needs anyway. Payload size is the same for A, B and C and is
addressed by the separate model and storage decision.

## Open questions

## Decision log
- 2026-12-06: User: the four MUST criteria are right as drafted; CPU fallback and Wake-on-LAN stay COULDs.
- 2026-12-06: User: server and GPU machine share the home LAN and reach each other both ways → pull (A) and push (B) are both possible; the network does not decide.
- 2026-12-06: User: chunking happens on the GPU worker → the semantic chunker stays possible; the server receives finished chunks.
- 2026-12-06: User: unsure about BGE-M3 hybrid because the vector database grew to hundreds of gigabytes → the split must not depend on the model; model and vector storage size become a separate decision.
- 2026-12-06: User: chose A (GPU worker pulls leased batches); model and vector storage get their own design session next.

## Decision
**Chosen:** A. It is the only option that meets all four MUSTs as designed:
the server keeps searching with a CPU query embedder while the GPU machine
is off, pending documents wait in the server's queue, and leases return an
interrupted batch to pending. It also meets the stateless-GPU and
model-mismatch SHOULDs, and its lease model is the fix the queue needs for
the double-claim bug anyway. B was the strongest alternative on effort, but
it keeps the single in-process loop with its known resume bugs and makes the
server responsible for noticing when the GPU machine is up; A moves that
responsibility to the worker, which simply drains the backlog whenever it
runs.

## Consequences
- Positive: the GPU machine becomes disposable; switching it on is enough to
  index the backlog. The server needs no GPU and drops `runtime: nvidia`.
- Positive: the same claim/results protocol can later run on the server's
  CPU as the fallback COULD, without a second pipeline.
- Negative: new API surface (claim, results) that must be authenticated with
  the API key, and a second container image to build and version.
- Negative: an indexing run now ends when its last part is embedded, which
  may be days after discovery; clients must show "waiting for embedding"
  rather than a stuck run.
- Accepted risk: chunks and vectors cross the LAN; with unquantized ColBERT
  this is large. Mitigated by the separate model and storage decision.
- Follow-up: benchmark CPU embedding on the Ryzen to size the fallback COULD.
- Follow-up: design session on embedding model and vector storage size.
- Follow-up: Wake-on-LAN stays a COULD for later.

## Resulting changes
- NO-TICKET.embedding-leases: queue rows get a lease state; server API to claim a batch of pending parts and to submit chunks with vectors, with model and chunker version check; expired leases return to pending (also fixes legacy T1.3)
- NO-TICKET.gpu-embedding-worker: worker container for the GPU machine that loops claim → chunk → embed → submit, with its own Compose file
- NO-TICKET.cpu-query-server: server embeds only queries on CPU, no longer embeds documents itself, drops the GPU requirement; runs complete when all parts are embedded
- NO-TICKET.pending-embedding-status: API and clients show how many documents are waiting for embedding
