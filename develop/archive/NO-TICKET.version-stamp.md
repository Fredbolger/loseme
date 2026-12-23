---
ticket: NO-TICKET
title: Every part reports its version and checks the protocol
status: archived
archived: 2026-12-23
scope: all
decision: NO-TICKET.nas-deployment
affects: [develop/specs/versions.md]
supersedes: []
created: 2026-12-23
---

# Every part reports its version and checks the protocol

## Motivation
The server is about to move to the NAS while the GPU worker and the
development stack stay on MasterMind (NO-TICKET.nas-deployment). Server,
worker and web client are then built and deployed at different times, and
nothing tells which version runs where: the root `VERSION` is not used at
runtime and the package versions stay at 0.1.0. A worker or web client that
no longer fits the server fails somewhere in the protocol instead of saying
so. The decision makes this change the first of three, so that every deploy
can show and check versions.

## Scope
In scope:
- One version for all parts, from the root `VERSION`, plus the git commit
  the image was built from, stamped into the server, worker and web client
  images.
- A protocol number for the API between server, worker and web client.
- `GET /version` on the server; the worker logs its version at start; the
  web client shows its own and the server's version.
- The server refuses embedding requests of a worker with another protocol;
  the web client warns when its protocol differs from the server's.
- The worker image installs PyTorch once: it was 19 GB because a CUDA 12.1
  torch was installed first and then replaced by a newer torch with a
  second set of NVIDIA libraries (added 2026-12-23 at the user's request).

Out of scope:
- Release and deploy scripts, registry, image tags (change
  registry-deploy), moving to the NAS (change move-to-nas).
- The CLI, the legacy web UI and the ingest sidecar.
- Bumping the package versions in the pyproject files and `package.json`;
  they stay unused.

## Delta

### develop/specs/versions.md (NEW SPEC)

#### Purpose
How server, embedding worker and web client report which version they run
and detect parts they cannot work with.

#### ADDED

##### VER-001: Every part reports its version and commit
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

##### VER-002: Parts with another protocol are refused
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

## Design
Follows NO-TICKET.nas-deployment (*Decision*: one version for all parts
plus a protocol number; *Resulting changes*: version-stamp).

- **Shared constants**: `core/loseme_core/version.py` with `PROTOCOL = 1`
  and `build_info()` → `{"version", "commit", "protocol"}`: the version from
  the `VERSION` file (path from `LOSEME_VERSION_FILE`, default the copy in
  the image), the commit from `LOSEME_COMMIT` (default `unknown`). Server and
  worker import it, so images built from one commit always agree.
- **Images**: `server/Dockerfile`, `server/Dockerfile.worker` and
  `client/npm/Dockerfile` copy `VERSION` and take a build argument
  `LOSEME_COMMIT` (default `unknown`) into the environment; the Compose
  files pass `LOSEME_COMMIT: ${LOSEME_COMMIT:-unknown}`. Until the release
  script exists (registry-deploy), builds set it by hand:
  `LOSEME_COMMIT=$(git rev-parse --short HEAD) docker compose … build`.
- **Server**: `routes/health.py` (or a small `routes/version.py`)
  `GET /version`, added to the API-key exemptions. `ClaimRequest` and
  `ResultsRequest` get an optional `protocol`; `identity_mismatch` also
  compares it and its 409 body adds `version`, `commit` and `protocol`.
- **Worker**: sends `protocol` in claims and results; logs `build_info()`
  at start; the existing 409 handling (`ServerRefused`, 5-minute wait) logs
  the server's version and protocol as well.
- **Web client**: `lib/version.ts` with `WEB_PROTOCOL = 1` and the build's
  version and commit (from `VERSION` and `LOSEME_COMMIT` at build time via
  `next.config.js` `env`); a pure function `versionLabel(...)` and
  `protocolWarning(...)` tested in `lib/version.test.ts`; a hook
  `useServerVersion` (`/version`, refetch 5 min); the header shows the
  versions and the warning.
- **Worker image size**: `server/Dockerfile.worker` no longer installs
  torch from the CUDA 12.1 index in its own step; `torch` is listed in
  `server/requirements-worker.txt` and installed in the same pip step as
  sentence-transformers and FlagEmbedding, so pip resolves one torch (the
  CUDA build from PyPI, the one the worker already ran) and one set of
  NVIDIA libraries.
- **Protocol constant in two languages**: a Python test reads
  `client/npm/web-next/lib/version.ts` and checks `WEB_PROTOCOL` equals
  `loseme_core.version.PROTOCOL`, so a bump in one is not forgotten in the
  other.
- **Tests**: Python through the `api` fixture of
  `tests/test_embedding_leases.py` and the worker tests of
  `tests/test_embedding_worker.py`; Vitest for the label and warning texts.

Alternatives considered:
- Exact version match instead of a protocol number: every server deploy
  would force a worker and client update (decision log).
- The worker checking `GET /version` at start: the claim refusal covers it
  and also catches a server updated while the worker runs.
- `GET /version` behind the API key: the deploy check and the web client's
  warning should work before a key is configured; the version is not secret
  on the LAN.

## Milestones

### M1: Version and protocol in server and worker (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `GET /version` returns version (from `VERSION`), commit (from `LOSEME_COMMIT`, else "unknown") and protocol, without an API key (VER-001); covered by tests
- [x] Claims and result submissions with another or no protocol number get 409 naming the server's version, commit and protocol, and lease or store nothing (VER-002); covered by tests
- [x] The worker sends its protocol, logs its version, commit and protocol at start, and on a protocol refusal logs both versions and protocols and waits 5 minutes (VER-001, VER-002); covered by tests in `tests/test_embedding_worker.py`
- [x] The server and worker images built with `LOSEME_COMMIT=<commit>` report it: `docker run --rm loseme-server:… python -c "from loseme_core.version import build_info; print(build_info())"` prints the version and commit (VER-001)
- [x] The worker image contains one torch and one set of NVIDIA libraries (`pip list` in the image) and its layers add up to at most 8 GB (`docker history`)

**Implementation Details:**
- `core/loseme_core/version.py`: `PROTOCOL = 1`, `build_info()`. The
  version comes from `LOSEME_VERSION_FILE` (set to `/app/VERSION` in the
  images) or the checkout's root `VERSION`; `unknown` if neither exists.
- `GET /version` lives in `routes/health.py` and is exempt from the API key.
- `identity_mismatch` checks the protocol first, so a worker of another
  protocol gets "Protocol differs from the server's" even if its model
  differs too. Every 409 now names the server's version, commit and
  protocol along with its model and chunker; a missing `protocol` counts as
  a mismatch.
- The worker adds `protocol` to every request in `EmbeddingClient`
  (constructor argument, default `PROTOCOL`); `IdentityRefused` carries the
  409's `detail`.
- Dockerfiles: `COPY VERSION`, `ARG LOSEME_COMMIT=unknown` and the
  environment as the last layers, so a new commit rebuilds only those.
  Compose passes `LOSEME_COMMIT: ${LOSEME_COMMIT:-unknown}`.
- Tests: `tests/test_version.py`, 12 tests, added to the unit list; 8 of
  them fail with the server and worker changes stashed (the other 4 cover
  `build_info` itself and a claim with the right protocol). In
  `tests/test_embedding_leases.py`, `CLAIM` now carries the protocol and
  the two 409 tests expect the build info in `server` as well. Unit suite
  406 passed; full suite 492 passed with the 17 known failures and 1
  collection error unchanged.
- Image check on the dev machine, built with `--build-arg
  LOSEME_COMMIT=c3ee163`: both `loseme-server` (3.27 GB) and
  `loseme-worker` (19 GB) print `{'version': '0.11', 'commit': 'c3ee163',
  'protocol': 1}`. The images were removed afterwards.
- README: a "Versions" note under Server Setup; `/version` in the exempt
  paths.
- Worker image, one torch (built on the dev machine from 90f5565 plus this
  build change): `pip list` shows torch 2.16.0+cu132 and only CUDA 13
  NVIDIA packages; site-packages 6.3 GB (before 7.8 GB); the layers add up
  to about 7.2 GB (before about 12.4 GB). `docker image ls` shows a disk
  usage of 10.9 GB (before 19 GB) and a content size of 3.65 GB; the disk
  usage counts the unpacked layers plus the compressed copy. The image
  still imports sentence_transformers and FlagEmbedding and prints the
  build info. Removed afterwards. The criterion first said "at most 8 GB
  in `docker image ls`"; that figure counts the compressed copy as well,
  so the user agreed to measure the layers (2026-12-23).

### M2: Versions in the web client (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] The header shows the web client's and the server's version and commit (VER-001); the texts covered by Vitest tests in `lib/version.test.ts`, the rendering checked with `tsc`
- [x] A protocol mismatch shows a warning naming both versions (VER-002); covered by Vitest tests in `lib/version.test.ts`
- [x] A Python test fails when `WEB_PROTOCOL` in `lib/version.ts` differs from the server's protocol number (VER-002)

**Implementation Details:**
- `lib/version.ts`: `WEB_PROTOCOL = 1`, the build's version and commit
  (`WEB_BUILD`), and the pure texts `versionLabel`, `versionsLine`
  ("web 0.12 (4d56f41) · server 0.12 (9b6f55d)", "server unknown" until
  `/version` answers) and `protocolWarning` (null when the protocols match
  or the server's is unknown). 7 Vitest tests in `lib/version.test.ts`.
- `hooks/useServerVersion.ts` fetches `/version` every 5 minutes. The
  header shows the versions line on the right; a mismatch adds an alert
  bar under the header naming both versions and protocols.
- `next.config.js` reads `VERSION` (`LOSEME_VERSION_FILE`, else the
  repository root) and `LOSEME_COMMIT` and inlines them as
  `LOSEME_WEB_VERSION` and `LOSEME_WEB_COMMIT`, so `npm run dev` on
  MasterMind shows the version too (commit `unknown` unless set).
  `client/npm/Dockerfile` copies `VERSION` and takes `LOSEME_COMMIT` in
  the build and runtime stages; `docker-compose.client.yml` passes it.
- `tests/test_version.py::test_web_client_protocol_equals_the_servers`
  reads `WEB_PROTOCOL` from `lib/version.ts`; it failed with
  `WEB_PROTOCOL = 2` (`assert 2 == 1`) and passes with 1.
- Checks: Vitest 27 passed (the two known broken files
  `lib/merge-search-results.test.ts` and `lib/source-tree.test.ts` still
  fail to load, as before); `tsc` reports errors only in those two files;
  Python unit suite 407 passed. The client image built with
  `LOSEME_COMMIT=stampck` (1.2 GB, 246 MB compressed) has
  `"0.11",commit:"stampck",protocol:1` in its layout bundle; removed
  afterwards.

### M3: Check on MasterMind (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] On MasterMind, after building server, worker and client with `LOSEME_COMMIT=$(git rev-parse --short HEAD)`: `curl localhost:8000/version` names the commit, the worker's start log names it, and the web client's header shows both (VER-001) (manual)
- [x] On MasterMind, a worker started from the image built before this change is refused: the server answers its claims with 409 and nothing is leased (VER-002) (manual)

**Implementation Details:**
- 2026-12-23 on MasterMind, built from 4e5817e: `/version` answered
  without a key with `{"version":"0.11","commit":"4e5817e","protocol":1}`;
  the worker logged `Worker 0.11 (4e5817e), protocol 1 started`; the
  header showed both versions; `torch.cuda.is_available()` was true in the
  new worker image (7.11 GB on MasterMind, before 19 GB).
- The image from before this change was untagged by the rebuild, so the
  refusal was checked with the claim such a worker sends (no `protocol`):
  409 "Protocol differs from the server's" naming version 0.11, commit
  4e5817e and protocol 1; `/embedding/status` then showed 0 parts being
  embedded. The user accepted this instead of the old image.

## Follow-ups
- The BGE-M3 download in `hf_cache` includes an ONNX copy of the weights
  that nothing uses (about 2.3 GB per cache); downloading only the PyTorch
  weights would roughly halve it, which matters on the NAS.

## Open questions
- None.
