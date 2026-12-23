# Versions

## Purpose
How server, embedding worker and web client report which version they run
and detect parts they cannot work with.

## Requirements

### VER-001: Every part reports its version and commit
All parts share one version, the root `VERSION` of the repository they were
built from, and report the git commit they were built from (`unknown` when
built without it). `GET /version` returns the server's `version`, `commit`
and `protocol`; it needs no API key. The embedding worker logs its version,
commit and protocol when it starts. The web client shows its own version and
the server's version and commit.
**Rationale:** server, worker and clients run on different machines and are
deployed at different times; the user must be able to tell what runs where
(NO-TICKET.nas-deployment).

**Scenarios:**
- Given a server built from commit 4d56f41 with `VERSION` 0.12
  When `GET /version` is requested without an API key
  Then it returns version "0.12", commit "4d56f41" and the protocol number.
- Given a server built without a commit
  When `GET /version` is requested
  Then the commit is "unknown".
- Given a worker built from commit 4d56f41 with `VERSION` 0.12
  When it starts
  Then its log names version 0.12, commit 4d56f41 and its protocol number.
- Given a web client 0.12 (4d56f41) and a server 0.12 (9b6f55d)
  When the user opens the web client
  Then it shows "0.12 (4d56f41)" for itself and "0.12 (9b6f55d)" for the server.

### VER-002: Parts with another protocol are refused
The protocol number changes only when the API between server, worker and
web client changes incompatibly. The worker sends its protocol number with
every claim and every result submission; the server refuses a request with
another or no protocol number with 409, naming its own version, commit and
protocol, and leases or stores nothing. The worker treats this like a
refused model or chunker: it logs its own and the server's version and
protocol and claims nothing for 5 minutes. The web client compares its
protocol with the server's and, when they differ, shows a warning naming
both versions.
**Rationale:** a worker or client that does not fit the server must say so
instead of failing somewhere in the protocol; a server deploy that keeps the
protocol does not force a worker or client update.

**Scenarios:**
- Given a server with protocol 2 and pending parts
  When a worker with protocol 1 claims
  Then the response is 409 naming the server's version, commit and protocol 2, and no part is leased.
- Given a worker that sends no protocol number
  When it claims
  Then the response is 409 and no part is leased.
- Given a part leased to a worker
  When the worker submits its result with another protocol number
  Then the response is 409 and the part is not stored.
- Given a server refusing the worker's protocol
  When the worker claims
  Then it logs its own and the server's version and protocol and claims again only after 5 minutes.
- Given a web client with protocol 1 and a server with protocol 2
  When the user opens the web client
  Then it shows a warning naming both versions.

## History
- NO-TICKET.version-stamp: Every part reports its version and checks the protocol (VER-001, VER-002)
