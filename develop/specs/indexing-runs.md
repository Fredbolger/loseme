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
a part is processed, whoever processed it, and when discovery stops. On
completion the run removes the chunks of documents that were not seen again
in its scope, as before.
**Rationale:** with a worker the last part may be embedded long after
discovery ended, and not by the server's loop.

**Scenarios:**
- Given a run whose discovery has stopped, with one part leased to a worker and none pending
  When the server's loop finds nothing to claim
  Then the run stays running.
- Given the same run
  When the worker's result for that part is accepted
  Then the run is completed.
- Given a run with no queued parts left
  When its discovery stops
  Then the run is completed.

## History
- NO-TICKET.paperless-filter-or: Paperless filters combine with OR (RUNS-001)
- NO-TICKET.embedding-leases: Leased embedding queue with claim and results API (RUNS-002)
