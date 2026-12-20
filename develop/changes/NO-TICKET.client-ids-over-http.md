---
ticket: NO-TICKET
title: Web client search works over plain HTTP
status: approved
scope: web
affects: [develop/specs/search.md]
supersedes: []
created: 2026-12-20
---

# Web client search works over plain HTTP

## Motivation
On 2026-12-20 the user opened the web client from another machine on the
LAN (`http://192.168.178.…`) and pressed search: nothing appeared, and the
server received no search request. The browser console showed
`TypeError: crypto.randomUUID is not a function`. Browsers offer
`crypto.randomUUID` only in secure contexts (HTTPS or `localhost`). The
search page calls it to give the new chat message an ID before it sends the
request, so the error ends the send before anything is shown or sent, and no
error toast appears.

LoSeMe is a local search engine that is used from other devices of the home
network, typically over plain HTTP, so search must work there.

## Scope
In scope:
- Sending a search, and showing its answer or error, from the web client
  opened over plain HTTP at a non-`localhost` address.

Out of scope:
- Serving the web client over HTTPS.
- Other browser APIs that need a secure context (none found in the client:
  `crypto.randomUUID` is its only use of one).
- An error toast for exceptions thrown before the search request; with the
  cause fixed, none are known.

## Delta

### develop/specs/search.md

#### ADDED

##### SEARCH-005: Searching from the web client over plain HTTP
A user can send a search from the web client when it is opened over plain
HTTP at any address, not only over HTTPS or on `localhost`. The query
appears in the conversation, is sent to the server, and the answer or an
error is shown.
**Rationale:** the client is used from other devices of the home network,
where browsers withhold the APIs reserved for secure contexts.

**Scenarios:**
- Given the web client opened at `http://192.168.178.10:3000`, where the browser offers no `crypto.randomUUID`
  When the user sends the query "invoice"
  Then the query appears in the conversation and a search request is sent to the server.

## Design
- A helper `newId()` in `client/npm/web-next/lib/` returns
  `crypto.randomUUID()` where the browser offers it, and otherwise a
  version-4 UUID built from `crypto.getRandomValues`, which browsers offer in
  every context. The four calls in `app/search/page.tsx` use it.
- IDs keep the UUID format, so nothing that stores or compares them changes.

Alternatives considered:
- `Math.random()`-based IDs: weaker and not needed; `getRandomValues` is
  available everywhere `randomUUID` is missing.
- A polyfill that assigns `crypto.randomUUID` globally: hides the dependency
  and changes a browser object for all code on the page.
- Serving the client over HTTPS: needs certificates on the home network;
  out of scope.

## Milestones

### M1: IDs without crypto.randomUUID (Status: PENDING)

**Acceptance Criteria:**
- [ ] With `crypto.randomUUID` absent, `newId()` returns distinct version-4 UUIDs, and with it present, its value (SEARCH-005); covered by `client/npm/web-next/lib/new-id.test.ts`, which fails without the fallback
- [ ] `app/search/page.tsx` no longer calls `crypto.randomUUID` directly (SEARCH-005); checked by `grep`
- [ ] From another machine on the LAN over plain HTTP, a search shows the query and its results, and the server log shows the `POST /search` from that machine (SEARCH-005) (manual)

## Follow-ups

## Open questions
- None.
