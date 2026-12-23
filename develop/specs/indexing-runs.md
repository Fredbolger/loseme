# Indexing runs

## Purpose
How indexing runs are started from the web client and shown to the user.

## Requirements

### RUNS-001: Queued runs are visible immediately
When the user queues a scan of a source from the web client, with or without
forced re-processing, the list of indexing runs includes the new run without
a manual page reload, even if the run already completed.
**Rationale:** a scan that skips only unchanged documents can finish within a
second; without this it looks as if nothing happened.

**Scenarios:**
- Given the runs list has been loaded
  When the user queues a scan without forced re-processing and the scan request succeeds
  Then the runs list is fetched again and contains the new run

### RUNS-002: A run completes when all its parts are done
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

### RUNS-003: The server does not embed documents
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

### RUNS-004: Runs show the parts that wait for embedding
The run list reports for each run its parts that wait for embedding
(pending or leased) and its failed parts. A run card of the web client
shows a running run with waiting parts as waiting for embedding, with their
number, and shows failed parts when there are any.
**Rationale:** a run whose discovery has ended stays running until a worker
has embedded its parts (RUNS-002, RUNS-003); its card must say why.

**Scenarios:**
- Given a run whose discovery has stopped, with 3 parts pending, 1 leased and 1 failed
  When the run list is requested
  Then the run reports 4 waiting parts and 1 failed part.
- Given that run in the web client
  When its run card is shown
  Then it reads "Waiting for embedding: 4" and "Failed: 1".
- Given a completed run without failed parts
  When its run card is shown
  Then it shows neither a waiting nor a failed count.

### RUNS-005: Deleting a run removes its queued parts
Deleting a run, or all runs, also removes their parts from the embedding
queue. Queued parts whose run no longer exists are removed when the server
starts.
**Rationale:** no worker can claim parts of a deleted run (QUEUE-001) and no
resume reaches them; they would stay in the queue forever and distort the
backlog (QUEUE-008). Their documents are queued again by the next scan of
their source.

**Scenarios:**
- Given a run with 2 pending parts and another run with 1 pending part
  When the first run is deleted
  Then its 2 parts are no longer queued
  And the other run's part still is.
- Given queued parts of several runs
  When all runs are cleared
  Then the queue is empty.
- Given a database with queued parts whose run no longer exists
  When the server starts
  Then those parts are removed and the parts of existing runs are kept.

## History
- NO-TICKET.paperless-filter-or: Paperless filters combine with OR (RUNS-001)
- NO-TICKET.embedding-leases: Leased embedding queue with claim and results API (RUNS-002)
- NO-TICKET.cpu-query-server: Server without document embedding and GPU (RUNS-002, RUNS-003)
- NO-TICKET.pending-embedding-status: Show what waits for embedding (RUNS-004, RUNS-005)
