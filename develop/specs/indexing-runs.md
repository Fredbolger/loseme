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

## History
- NO-TICKET.paperless-filter-or: Paperless filters combine with OR (RUNS-001)
