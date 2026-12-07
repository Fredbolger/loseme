---
ticket: NO-TICKET
title: Paperless filters combine with OR
status: archived
scope: all
affects: [develop/specs/paperless.md, develop/specs/indexing-runs.md]
supersedes: []
created: 2026-12-07
archived: 2026-12-07
---

# Paperless filters combine with OR

## Motivation
A Paperless source can select documents by tags, correspondents and document
types. Today the selections of different kinds are combined with AND: a source
with tag "travel" and document type "invoice" indexes only travel invoices,
not all travel documents plus all invoices. Users expect each selection to add
documents to the source.

Because of this, a rescan without force found nothing new to index and
finished within a second. The runs list does not refresh after a scan is
queued, so the run seemed not to happen at all (confirmed by the user on
2026-12-07: the run appeared after a page reload).

Both block building the search evaluation set,
which needs the right Paperless documents indexed.

## Scope
In scope:
- Documents matching any selected tag, any selected correspondent or any
  selected document type are part of the source (OR across and within kinds).
- A document matching several selections is indexed once.
- The runs list shows a newly queued run without a manual reload.

Out of scope:
- Rules that combine conditions with AND (e.g. "tag travel AND type invoice");
  a later change may add multi-condition filters.
- Removing documents that were indexed under an earlier scope of the same
  source but no longer match (see *Open questions*).
- Live progress updates of running runs beyond the existing polling.

## Delta

### develop/specs/paperless.md (NEW SPEC)

#### Purpose
How a Paperless-ngx source decides which Paperless documents it indexes.

#### ADDED

##### PAPERLESS-001: Whitelist selection
A Paperless source indexes only documents that are explicitly selected by its
scope. A scope with no tags, no correspondents and no document types selected
indexes no documents.
**Rationale:** a Paperless instance can hold far more than the user wants
searchable; nothing is indexed by accident.

**Scenarios:**
- Given a Paperless source with no tags, correspondents or document types selected
  When the source is scanned
  Then no documents are discovered

##### PAPERLESS-002: Selections combine with OR
A document belongs to a Paperless source when it has at least one selected
tag, or its correspondent is a selected correspondent, or its document type is
a selected document type. Each document is discovered at most once per scan,
however many selections it matches.

**Scenarios:**
- Given a Paperless source with tag "travel" and document type "invoice" selected
  And document A has tag "travel" and type "letter"
  And document B has no tags and type "invoice"
  And document C has tag "travel" and type "invoice"
  And document D has no tags and type "letter"
  When the source is scanned
  Then A, B and C are discovered, each exactly once, and D is not
- Given a Paperless source with tags "travel" and "tax" selected
  When the source is scanned
  Then documents with either tag are discovered

### develop/specs/indexing-runs.md (NEW SPEC)

#### Purpose
How indexing runs are started from the web client and shown to the user.

#### ADDED

##### RUNS-001: Queued runs are visible immediately
When the user queues a scan of a source from the web client, with or without
forced re-processing, the list of indexing runs includes the new run without
a manual page reload, even if the run already completed.
**Rationale:** a scan that skips only unchanged documents can finish within a
second; without this it looks as if nothing happened.

**Scenarios:**
- Given the runs list has been loaded
  When the user queues a scan without forced re-processing and the scan request succeeds
  Then the runs list is fetched again and contains the new run

## Design
Paperless-ngx combines the query parameters `tags__id__in`,
`correspondent__id__in` and `document_type__id__in` with AND when they are
sent in one request, which is the cause of the bug. The Paperless ingestion
source will instead issue one paginated query per selected kind (only for
kinds with a non-empty selection) and merge the results by Paperless document
id, keeping the first occurrence. The API client's single-request filter
stays available unchanged for other callers.

For RUNS-001 the web client's scan mutation invalidates the cached runs list
on success, in addition to the documents it already invalidates.

Alternatives considered:
- Paperless `query=` full-text syntax with `OR`: depends on the search index
  and its syntax for ids, harder to test; rejected.
- Fetching all documents and filtering locally: transfers the whole instance
  on every scan; rejected.

## Milestones

### M1: OR across selection kinds (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] PAPERLESS-002: a unit test with a stubbed Paperless API client shows that a scope with a tag and a document type discovers documents matching either, each exactly once; the test fails on the current code
- [x] PAPERLESS-002: the stubbed client receives no request that combines two filter kinds
- [x] PAPERLESS-001: a unit test shows that an empty scope discovers no documents and makes no document request
- [x] Scanning a real Paperless source with tag "travel" and type "invoice" discovers travel documents that are not invoices (manual)

**Implementation Details:**
- The Paperless ingestion source queries Paperless once per selection kind with a non-empty selection and merges the results by document id, keeping the first occurrence. The API client is unchanged.
- Tests: new `tests/test_paperless_filters.py` (5 tests, added to the unit list in `run_tests.sh`). Its fake client ANDs filter kinds within one request, like Paperless. On the old code the three OR tests fail; the PAPERLESS-001 test and the single-kind test pass before and after.
- Test totals, run inside the `loseme-server` image with pytest added: unit 250 passed; `tests/test_search_eval.py` 35 passed, 1 skipped (run on its own: collected together with the other unit files it fails on a `scripts` package name clash in that image, also on the parent branch). Integration: the same 8 failures as on the parent branch `NO-TICKET-search-eval-set` (7 in `TestSearchEndpoints`, 1 in `TestPreviewResultModel`), none related to Paperless.
- Branch created from `NO-TICKET-search-eval-set`, not `master`: `master` does not contain `develop/` yet.
- Manual check confirmed by the user on 2026-12-07 after deploying `baac813`.

### M2: Runs list refreshes after a scan (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] RUNS-001: a unit test shows that a successful scan invalidates the runs list query, with and without forced re-processing; the test fails on the current code
- [x] After a non-forced scan of a Paperless source, the new run appears on the Runs page without a reload (manual)

**Implementation Details:**
- The scan mutation's success handling moved into `lib/scan-queued.ts` (`onScanQueued`): same toast texts, invalidates `['documents']` as before and now also the runs list. The runs list key is a shared constant used by `hooks/useRuns.ts` too, so the two cannot drift apart.
- Extracted into a plain function because the web tests run in a node environment without React rendering.
- Tests: new `lib/scan-queued.test.ts` (3 tests), run in `node:20-alpine` (`npm ci` fails inside the sandbox). With the runs list invalidation removed, both RUNS-001 tests fail.
- `npm test`: the 3 new tests pass; `lib/source-tree.test.ts` and `lib/merge-search-results.test.ts` fail to load because of wrong import paths, as on the parent branch (see Follow-ups).
- `npm run lint` cannot run: there is no ESLint config, and `next lint` stops at an interactive setup prompt. Instead `tsc --noEmit`: 7 errors, all in those two test files, identical to the parent branch.
- Manual check confirmed by the user on 2026-12-07.

## Follow-ups
- Stale cleanup is keyed on the run's exact scope: after a source's scope is
  edited, documents indexed under the old scope that no longer match are never
  removed. Kept out of this change (proposed to the user, 2026-12-07).
- `lib/source-tree.test.ts` and `lib/merge-search-results.test.ts` import
  `../source-tree`, `../merge-search-results` and `../types`, but the modules
  sit next to them; both files fail to load, so `npm test` is red.
- The Next.js client has no ESLint config; `npm run lint` stops at an
  interactive prompt.

## Open questions
