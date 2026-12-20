# Embedding queue

## Purpose
How document parts waiting for chunking and embedding are handed out to the
server's own indexing loop and to embedding workers, and how their results
come back.

## Requirements

### QUEUE-001: Parts are leased to one claimant at a time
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

## History
- NO-TICKET.embedding-leases: Leased embedding queue with claim and results API (QUEUE-001, QUEUE-002, QUEUE-003, QUEUE-004, QUEUE-005)
