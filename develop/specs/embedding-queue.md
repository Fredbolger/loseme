# Embedding queue

## Purpose
How document parts waiting for chunking and embedding are handed out to
embedding workers, and how their results come back.

## Requirements

### QUEUE-001: Parts are leased to one claimant at a time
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

### QUEUE-002: Expired leases return to pending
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

### QUEUE-003: Embedding model and chunker must match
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

### QUEUE-004: Unchanged parts are not handed out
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

### QUEUE-005: Submitting results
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

### QUEUE-006: Worker protocol
The server offers embedding workers the following routes and formats, the
contract of QUEUE-001 to QUEUE-005. Both routes need the
`X-API-Key` header like every API route (401 without it).

```
POST /embedding/claim
  {"model": "bge-m3", "chunker": {"name": "semantic", "version": "1.0"},
   "limit": 16,            # 1–256, default 16
   "lease_seconds": 600}   # 30–3600, default 600
→ 200 {"parts": [{"document_part_id", "lease_token", "lease_expires_at",
        "run_id", "text", "checksum", "source_type", "source_instance_id",
        "device_id", "source_path", "unit_locator", "content_type",
        "extractor_name", "extractor_version",
        "metadata_json": {...}, "scope_json": {...},
        "created_at", "updated_at"}]}
  # "parts" is empty when nothing is claimable
→ 409 {"detail": "...", "server": {"model": ..., "chunker": {"name": ..., "version": ...}}}
→ 422 for values outside the bounds

POST /embedding/results
  {"model": ..., "chunker": {...},
   "parts": [                       # at most 256
     {"document_part_id", "lease_token",
      "chunks": [{"id", "text", "index",   # index ≥ 0
                  "unit_locator", "metadata": {...},
                  "dense": [float, ...],
                  "sparse": {"<token id>": weight, ...} | null,
                  "colbert": [[float, ...], ...] | null}]}]}
→ 200 {"accepted": ["<document_part_id>", ...],
       "refused": [{"document_part_id", "reason"}]}
→ 409 as for a claim; nothing is stored
```

- `lease_expires_at` is a UTC time without zone, `YYYY-MM-DDTHH:MM:SS.ffffff`.
- Sparse token IDs are JSON object keys, so they are digit strings.
- Refusal reasons include `stale lease token`, `chunk <id>: dense vector
  missing`, `chunk <id>: dense size <n>, expected <m>`, `chunk <id>: sparse
  vector missing`, `chunk <id>: per-token vectors missing` and `storage
  error: …`. A refused part stays leased to the worker until its lease
  expires, so the worker may resend it.
- A chunk's source type, path, device and part ID are taken from the queued
  part, not from the worker.

**Rationale:** the GPU worker (NO-TICKET.gpu-embedding-worker) is built
against this contract.

**Scenarios:**
- Given a server with an API key configured
  When a claim or a result is sent without the `X-API-Key` header
  Then the server answers 401.
- Given part P leased with token T under `qdrant-dense-sparse`
  When a result for P with token T sends chunk D1 with an 8-value dense vector and the sparse vector `{"17": 0.4}`
  Then the response is `{"accepted": [], "refused": [{"document_part_id": "P", "reason": "chunk D1: dense size 8, expected 1024"}]}`.

### QUEUE-007: Claims name the vectors the server needs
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

### QUEUE-008: The embedding backlog is reported
`GET /embedding/status` reports, over all runs, the queued parts by state:
`waiting` (pending, or with an expired lease, in running runs not asked to
stop: a worker can claim them), `embedding` (leased, the lease not
expired), `paused` (pending, or with an expired lease, in other runs, such
as interrupted runs or runs asked to stop) and `failed`, and
`last_claim_at`, the time of the last claim any worker made since the
server started, or null. Parts whose run no longer exists are not counted.
It needs the `X-API-Key` header like every API route. The web client's dashboard shows the waiting and
embedding parts and when a worker last asked for work.
**Rationale:** documents are embedded only while a worker runs; the user
must see whether the backlog waits for the GPU machine or is being worked
on (NO-TICKET.three-tier-split).

**Scenarios:**
- Given a running run with parts P1 and P2 pending, P3 leased and P4 failed, and an interrupted run with part P5 pending
  When the embedding status is requested
  Then it reports waiting 2, embedding 1, paused 1 and failed 1.
- Given a pending part whose run no longer exists
  When the embedding status is requested
  Then the part is not counted.
- Given no worker has claimed since the server started
  When the embedding status is requested
  Then `last_claim_at` is null
  And after a worker's claim, even one that receives no parts, it is the time of that claim.
- Given the status reports 2 waiting parts and a claim 5 minutes ago
  When the user opens the dashboard of the web client
  Then it shows 2 parts waiting for embedding and that a worker last asked 5 minutes ago.

## History
- NO-TICKET.embedding-leases: Leased embedding queue with claim and results API (QUEUE-001, QUEUE-002, QUEUE-003, QUEUE-004, QUEUE-005; QUEUE-006 promoted from its Design and Implementation Details at sync)
- NO-TICKET.gpu-embedding-worker: GPU embedding worker (QUEUE-007)
- NO-TICKET.cpu-query-server: Server without document embedding and GPU (QUEUE-001, QUEUE-004)
- NO-TICKET.pending-embedding-status: Show what waits for embedding (QUEUE-008)
