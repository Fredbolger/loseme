---
ticket: NO-TICKET
title: Show what waits for embedding
status: archived
archived: 2026-12-23
scope: all
decision: NO-TICKET.three-tier-split
affects: [develop/specs/embedding-queue.md, develop/specs/indexing-runs.md]
supersedes: []
created: 2026-12-23
---

# Show what waits for embedding

## Motivation
Since NO-TICKET.cpu-query-server only embedding workers index documents. A
scan whose new parts wait for a worker stays *running*, and its progress
bar stops short of 100 % with no hint why: the user cannot tell whether the
backlog is waiting for the GPU machine, being embedded right now, or stuck.
The decision NO-TICKET.three-tier-split lists this as a SHOULD ("clients
can see how many documents are waiting for embedding") and as its fourth
change.

## Scope
In scope:
- An API reporting the embedding backlog: parts waiting, being embedded,
  held by stopped runs and failed, plus when a worker last asked for work.
- Per run: its waiting and failed parts in the run list.
- Deleting runs removes their queued parts; the parts left behind by
  runs deleted earlier are removed by a migration.
- The Next.js client: a backlog tile on the dashboard, and the waiting and
  failed counts on each run card.

Out of scope:
- The legacy web UI (`client/web/`) and the CLI.
- Retrying failed parts, Wake-on-LAN, notifications.
- A history of worker activity; only the last contact since the server
  started is known.

## Delta

### develop/specs/embedding-queue.md

#### ADDED

##### QUEUE-008: The embedding backlog is reported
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

### develop/specs/indexing-runs.md

#### ADDED

##### RUNS-004: Runs show the parts that wait for embedding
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

##### RUNS-005: Deleting a run removes its queued parts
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

## Design
Follows NO-TICKET.three-tier-split ("Resulting changes":
pending-embedding-status; "the pending count is a simple query").

- **Server**:
  - `storage/metadata_db/document_parts_queue.py`: one grouped count over
    `document_parts_queue` joined with `indexing_runs` for the status, and a
    per-run count of open and failed parts for the run list (one query for
    all runs, not one per run).
  - `routes/embedding.py`: `GET /embedding/status`; the claim route records
    the time of every claim with a matching identity in a module variable
    (refused claims do not count). In memory only: it is null after a
    restart until the next claim, which happens within the worker's poll
    interval (30 s by default).
  - `routes/runs.py`: `/runs/list` adds `waiting_part_count` and
    `failed_part_count` to every run.
- **Deleting runs**: `delete_run` and `clear_all_runs` in
  `storage/metadata_db/indexing_runs.py` also delete the runs' queue rows,
  in the same connection. Migration 015 deletes queue rows without a run
  (runs at server start like the others). A foreign key with `ON DELETE
  CASCADE` would need a table rebuild in SQLite and `PRAGMA foreign_keys`
  on every connection; explicit deletes are simpler.
- **Next.js client** (`client/npm/web-next/`):
  - `lib/types.ts`: the two run fields and an `EmbeddingStatus` type.
  - a hook `useEmbeddingStatus` (refetch every 30 s), a dashboard
    `StatTile` "Waiting for embedding" with the waiting and embedding counts
    and "worker last asked <relative time>" or "no worker since server
    start".
  - `RunCard`: below the counters, "Waiting for embedding: N" for a running
    run with waiting parts and "Failed: N" when failed parts exist.
- The texts of tile and run card come from pure functions in
  `lib/embedding-backlog.ts` (backlog summary, last-claim phrase, run card
  lines), so the client's Vitest setup (node environment, no component
  rendering) can test them; the components only render their results.
- **Tests**: Python tests through the real app (`api` fixture of
  `tests/test_embedding_leases.py`); `lib/embedding-backlog.test.ts`.

Alternatives considered:
- Counts only per run, no global status: the dashboard could sum them, but
  "is a worker running?" needs the last claim time anyway.
- Persisting the last claim time in SQLite: survives restarts, but one more
  write per claim for a value that is refreshed within 30 s.

## Milestones

### M1: Backlog in the API (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `GET /embedding/status` reports waiting, embedding, paused and failed parts as in QUEUE-008's first scenario, and requires the API key (QUEUE-008); covered by tests
- [x] `last_claim_at` is null before the first claim, set by a claim without parts, and not set by a refused claim (QUEUE-008); covered by tests
- [x] `/runs/list` reports `waiting_part_count` and `failed_part_count` as in RUNS-004's first scenario (RUNS-004); covered by a test
- [x] Deleting one run or all runs removes their queued parts, migration 015 removes queued parts without a run and keeps the others, and the status does not count parts without a run (RUNS-005, QUEUE-008); covered by tests
- [x] On MasterMind, after the server restart the status no longer reports the 6184 parts of deleted runs (RUNS-005) (manual)

**Implementation Details:**
- `document_parts_queue.count_backlog()`: one query over the queue, joined
  with `indexing_runs`. A lease that has expired counts as waiting (or
  paused), not as embedding, because a worker can claim it again
  (QUEUE-002); otherwise a worker that died would show parts "embedding"
  until the next claim. Leased parts of a run asked to stop count as
  embedding: a worker still holds them.
- `count_parts_by_run()`: one grouped query for all runs; `/runs/list`
  reports 0 and 0 for runs without queued parts.
- `routes/embedding.py`: `_last_claim_at` (UTC, ISO 8601 with offset) is
  set after the identity check, so refused claims do not count.
- Tests: `tests/test_embedding_status.py` (10 tests, added to the unit
  list in `run_tests.sh`). All 10 fail without the server change (checked
  with the server files stashed).
- RUNS-005 (added after 6184 parts of 8 deleted runs showed up as paused on
  MasterMind; approved by the user 2026-12-23): `delete_run` and
  `clear_all_runs` delete the queue rows and the run rows in one
  transaction; migration `015_queue_orphans.py` deletes queue rows without
  a run once, at the first server start after the update (no new ones can
  appear afterwards); `count_backlog` joins the runs with an inner join, so
  parts without a run are not counted. 4 more tests in
  `tests/test_embedding_status.py`; all 4 fail without the fix.
- Unit suite 394 passed; full suite 480 passed with the 17 known failures
  and 1 collection error unchanged.
- README: the queue paragraph mentions `GET /embedding/status`.

### M2: Backlog in the web client (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] The dashboard tile shows waiting and embedding parts and the time of the last claim, or that no worker asked since the server started (QUEUE-008); its texts covered by Vitest tests in `lib/embedding-backlog.test.ts`
- [x] A run card shows "Waiting for embedding: N" and "Failed: N" as in RUNS-004's scenarios, and neither for a completed run without failed parts (RUNS-004); its texts covered by Vitest tests in `lib/embedding-backlog.test.ts`, the rendering checked with `tsc`
- [x] On MasterMind, with the worker stopped, a scan of a new file shows the run as waiting for embedding and the dashboard counts the part; after the worker starts, both clear within a minute (QUEUE-008, RUNS-004) (manual)

**Implementation Details:**
- `lib/embedding-backlog.ts`: `backlogTile` (value: waiting parts; detail:
  "N being embedded · worker last asked …"), `lastClaimPhrase` (just now,
  minutes, hours, else the date; null or unreadable → "no worker since
  server start"), `runBacklogLines` (the waiting line only for running
  runs, as in RUNS-004; missing counts from an older server → no lines).
- `hooks/useDashboard.ts`: `useEmbeddingStatus` (refetch 30 s). The
  dashboard gets a fifth `StatTile` ("Waiting for embedding", grid
  `lg:grid-cols-5`); `StatTile` has an optional `detail` line.
  `RunCard` shows the lines between the counters and the progress bar.
- Tests: `lib/embedding-backlog.test.ts`, 15 tests, all pass; `tsc
  --noEmit` reports no error in changed files.
- `npm test` also reports 2 failed test files that fail without this
  change too: `lib/source-tree.test.ts` and
  `lib/merge-search-results.test.ts` import `../source-tree` and
  `../merge-search-results` (one directory too high) since the client was
  added; see Follow-ups.

## Follow-ups
- Two Vitest files of the Next.js client (`lib/source-tree.test.ts`,
  `lib/merge-search-results.test.ts`) import their modules from the wrong
  directory and never ran.

## Open questions
- None.
