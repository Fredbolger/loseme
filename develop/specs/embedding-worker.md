# Embedding worker

## Purpose
How the embedding worker on the GPU machine drains the server's queue of
parts waiting for chunking and embedding, using the protocol of
`develop/specs/embedding-queue.md`.

## Requirements

### WORKER-001: The worker drains the queue while it runs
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

### WORKER-002: Worker results are reproducible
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

### WORKER-003: The worker survives an unavailable or refusing server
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

### WORKER-004: The worker holds no state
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

## History
- NO-TICKET.gpu-embedding-worker: GPU embedding worker (WORKER-001, WORKER-002, WORKER-003, WORKER-004)
- NO-TICKET.cpu-query-server: Server without document embedding and GPU (WORKER-002)
