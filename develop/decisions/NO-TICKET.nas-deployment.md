---
ticket: NO-TICKET
title: Deploying the server to the NAS and keeping versions in sync
status: accepted
supersedes: []
superseded_by:
yields: [NO-TICKET.version-stamp, NO-TICKET.registry-deploy]
created: 2026-12-23
decided: 2026-12-23
---

# Deploying the server to the NAS and keeping versions in sync

## Context
With NO-TICKET.three-tier-split done (VERSION 0.11), the server embeds only
queries on the CPU and a GPU worker embeds documents. The user wants the
tiers on their machines (user, 2026-12-23):

- **NAS** (always on, the "Ryzen" of `develop/VISION.md`): AOOSTAR WTR Pro,
  AMD Ryzen (amd64), Proxmox VE with OpenMediaVault running inside it,
  16 GB RAM. Should run the server and Qdrant.
- **MasterMind** (GPU machine, switched on occasionally): development
  happens here, and the GPU worker runs here.
- A version developed on MasterMind must be easy to deploy to the NAS, and
  server, worker and clients must stay in sync.
- Docker runs inside the OpenMediaVault VM (user, 2026-12-23).
- Indexed files live both on the NAS (OMV shares) and on MasterMind (user,
  2026-12-23). Clients extract text on the machine that holds the files and
  send it to the server (VISION: file content stays on its device), so a
  client/ingest stack is needed on each machine with files; server-side
  previews on the NAS can only open files on the NAS.
- MasterMind keeps its own development stack (server, Qdrant, test or
  copied data); the GPU worker there serves the NAS server (user,
  2026-12-23).
- The existing index on MasterMind is moved to the NAS once (metadata and
  Qdrant volumes), not re-embedded (user, 2026-12-23).
- The OpenMediaVault VM is assigned 11 GB and uses about 4.1 GB when idle
  (user, 2026-12-23) of the NAS's 16 GB.
- Gitea, the git remote, runs on the NAS (user, 2026-12-23); its container
  registry is on the same LAN machine as the deploy target.

How it runs today (everything on MasterMind):
- `docker-compose.server.yml`: images built locally from the checkout
  (`loseme-core`, `loseme-server` 3.24 GB, CPU-only torch) plus
  `qdrant/qdrant`; named volumes `metadata` (SQLite), `qdrant_data`,
  `hf_cache` (BGE-M3 model files, about 2.3 GB); a bind mount
  `${LOSEME_HOST_ROOT}:/mnt/userdata` for server-side previews; secrets and
  settings in the git-ignored `.env.server`.
- `docker-compose.worker.yml`: project `loseme-worker`, NVIDIA runtime,
  reaches the server through `LOSEME_API_URL` (today
  `host.docker.internal:8000`); its only state is `hf_cache`.
- `docker-compose.client.yml`: Next.js client (port 3000) and the Python
  ingest sidecar (3001), both bind-mounting `${LOSEME_HOST_ROOT}`.
- The server's LLM answers call Ollama at `LOSEME_LLM_URL` (default
  `host.docker.internal:11434`, so on the server's machine); the web UI calls
  Ollama directly at the API host on port 11434 (README "Search Tab").
- Database migrations (`server/storage/metadata_db/migrations/`) run when
  the server starts and are not reversible; Qdrant collections are changed
  only by explicit scripts.
- Compatibility checks today: the worker must use the server's embedding
  model and chunker (QUEUE-003, 409 otherwise). Nothing else is checked: the
  root `VERSION` (0.11) is not used at runtime, the package versions
  (`server/`, `core/`, `client/` pyproject, web client `package.json`) stay
  at 0.1.0, and nothing reports which version or commit runs where.
- Git remote: a self-hosted Gitea (it also offers a container registry).
- Resource use (from earlier measurements): the dense + sparse collection is
  about 1.2 GB on disk for about 85 000 points; the server loads BGE-M3 on
  the CPU for queries (about 2–3 GB RAM).

## Criteria
- MUST: Server, Qdrant and the metadata database run on the NAS within the RAM of its OpenMediaVault VM (11 GB) next to Proxmox and OpenMediaVault, and search works while MasterMind is off.
- MUST: One command on MasterMind deploys a given version (normally the current commit) to the NAS.
- MUST: The data on the NAS survives a deploy; before a deploy that may migrate the database there is a backup to return to.
- MUST: The worker and the clients notice when they do not match the server's version, instead of failing in obscure ways.
- SHOULD: Going back to the previous version is one command.
- SHOULD: Server, worker and web client report their version and git commit.
- SHOULD: Development and tests on MasterMind do not touch the NAS's data.
- SHOULD: No new always-on infrastructure beyond what the NAS runs anyway.
- COULD: The same command also updates the worker on MasterMind.
- COULD: Deploys happen automatically on a push to a release branch.
- WON'T: Cloud CI/CD, Kubernetes, or high availability.
- WON'T: Syncing the user's files between machines (VISION non-goal).

## Options

### A: Build on the NAS from git
`scripts/deploy nas [ref]` on MasterMind: checks that the ref is pushed, then
over SSH on the NAS backs up the volumes, `git fetch && git checkout <ref>`,
`docker compose -f docker-compose.server.yml up -d --build`, and waits for
`/version` to report the commit.

**Pros:**
- Simplest; no registry; the NAS checkout shows exactly what runs.
- Docker layer cache on the NAS: code-only changes rebuild in seconds.

**Cons:**
- The NAS builds: a torch or requirements change downloads and installs
  about 1 GB there, minutes of CPU and RAM pressure next to the running
  server.
- Needs git, the repository and a build toolchain on the NAS.
- Rollback rebuilds the old ref (fast only while its layers are cached).

**Rejected:** builds on the NAS compete with the running server for CPU and
RAM, and the image deployed is not the one tested on MasterMind.

### B: Build on MasterMind, push to the Gitea registry, the NAS pulls
`scripts/deploy nas`: builds the images on MasterMind tagged with the
version and commit (`loseme-server:0.11-4d56f41`), pushes them to the Gitea
container registry, then over SSH on the NAS backs up, sets the tag in its
`.env` and runs `docker compose pull && up -d`.

**Pros:**
- The NAS never builds; it runs exactly the image tested on MasterMind.
- Rollback is switching back to the previous tag (still on the NAS).
- The same tagged images can serve the worker and the clients.

**Cons:**
- Needs the Gitea registry enabled and logins on both machines.
- Pushes go through Gitea; the torch layer (about 1 GB) is pushed again
  whenever it changes.
- Two places to keep tidy (old tags in the registry and on the NAS).

### C: Remote Docker daemon over SSH
MasterMind runs Compose against the NAS's Docker daemon
(`DOCKER_HOST=ssh://nas` or a Docker context): `docker compose --context
nas -f docker-compose.server.yml --env-file .env.nas up -d --build` sends the
working tree as build context; the build runs on the NAS.

**Pros:**
- No git checkout, registry or copy step on the NAS; one Docker command.
- Can deploy uncommitted work (also a con).

**Cons:**
- Builds still run on the NAS (as in A).
- The version on the NAS is whatever was in the working tree; nothing ties
  it to a commit unless the script refuses dirty trees.
- Bind mounts and `env_file` paths are resolved on different machines,
  which is easy to get wrong.

**Rejected:** builds on the NAS like A, and a deployed version need not
match any commit.

### D: Copy images with docker save / load
`scripts/deploy nas`: builds and tags on MasterMind, then
`docker save loseme-server:<tag> | ssh nas docker load`, backup, `up -d`.

**Pros:**
- No registry and no builds on the NAS.

**Cons:**
- Copies the whole image (about 3 GB) on every deploy, no layer reuse.
- Old images pile up on the NAS without the registry's bookkeeping.

**Rejected:** Gitea's registry runs on the NAS anyway, so B gets the same
result with layer reuse instead of copying 3 GB per deploy.

## Evaluation
MUSTs: all four options can run the server on the NAS, deploy in one
command and back up before a deploy; the version check is the same in all
of them (lockstep version plus protocol, see Decision). They differ in
where images are built and how they get to the NAS.

| Criterion | A: build on NAS | B: registry | C: remote daemon | D: save/load |
|---|---|---|---|---|
| RAM/CPU on the NAS during deploy (MUST fit) | build next to the running server | pull only | build next to the running server | load only |
| Deploys the tested image | no, rebuilt | yes | no, rebuilt | yes |
| Rollback in one command (SHOULD) | rebuild old ref | switch tag | rebuild | old image if kept |
| No new always-on infrastructure (SHOULD) | yes | yes, Gitea already runs on the NAS | yes | yes |
| Ties the deploy to a commit | yes | yes (tag) | no | yes (tag) |
| Transfer per deploy | git diff + package downloads | changed layers | build context | whole image, about 3 GB |
| Setup effort | low | medium: registry login on both machines | low | low |

B is the only option that deploys exactly what was tested on MasterMind
without building on the NAS, and its extra requirement (a registry) is
already met by the Gitea on the NAS.

## Open questions

## Decision log
- 2026-12-23: User: indexed files live on the NAS and on MasterMind → a client stack per machine with files; previews on the NAS only for NAS files.
- 2026-12-23: User: Docker runs in the OpenMediaVault VM → no new VM or LXC.
- 2026-12-23: User: MasterMind keeps its own development stack → the NAS holds the only production data; the worker points at the NAS.
- 2026-12-23: User: the existing index moves to the NAS → a one-time copy of the metadata and Qdrant volumes.
- 2026-12-23: User: the OpenMediaVault VM has 11 GB, about 4.1 GB used when idle → the server fits; RAM is to be measured after the move.
- 2026-12-23: User: Gitea runs on the NAS → its registry adds no infrastructure; favors B.
- 2026-12-23: User: build on MasterMind and deploy through the registry → B chosen.
- 2026-12-23: User: one version for all parts plus a protocol number → lockstep `VERSION`, protocol checked by worker and clients.

## Decision
**Chosen:** B, build on MasterMind and deploy through the Gitea registry,
with one version for all parts plus a protocol number.

- **Deploy**: a release builds the server, worker and web client images on
  MasterMind, tags them `<VERSION>-<commit>` and pushes them to the Gitea
  registry; `deploy nas [tag]` backs up the NAS's data, pulls the tag and
  restarts the server there, then waits until `/version` reports it.
  Rollback deploys the previous tag (and restores the backup if the newer
  version migrated the database).
- **Versioning**: every image is stamped with the root `VERSION` and the git
  commit; `GET /version` reports version, commit and protocol. The
  protocol number changes only when the API between server, worker and
  clients changes incompatibly; the worker refuses to work with a server of
  another protocol and says so, the web client shows both versions and
  warns on a protocol mismatch.

Against the criteria: the NAS only pulls and runs images, so deploys do not
compete with the running server for RAM (MUST); the deployed image is the
one tested on MasterMind and is tied to a commit; rollback is a tag switch
(SHOULD); Gitea already runs on the NAS, so no new always-on service
(SHOULD). A (build on the NAS) was the strongest alternative, being the
simplest, but it rebuilds on the NAS next to the running server and deploys
an image that was never tested. Lockstep versions keep one number to talk
about; the separate protocol number avoids forcing a worker or client
update on every server deploy.

## Consequences
- Positive: one command deploys or rolls back; every part reports what runs;
  mismatched workers stop with a clear message instead of failing
  somewhere in the protocol.
- Positive: the NAS needs only Docker, Compose, a registry login and a
  `.env` with its settings; no repository or build toolchain.
- Negative: a release needs the registry login on MasterMind; images are
  pushed to Gitea (changed layers only), and old tags must be pruned.
- Negative: the protocol number must be bumped by hand when the API between
  parts changes; a forgotten bump hides an incompatibility (mitigation: a
  test that the worker's and server's protocol constants match).
- Accepted risk: the server (about 3 GB) and Qdrant share the VM's 11 GB
  with OpenMediaVault, Gitea and the other services (about 4.1 GB idle);
  measure RAM after the move and set memory limits if needed.
- Accepted risk: database migrations are not reversible; rollback across a
  migration restores the backup and loses what was indexed since.
- Follow-up: LLM answers call Ollama at `LOSEME_LLM_URL`, which must point
  to MasterMind; answers work only while MasterMind is on. The web UI's
  direct Ollama call (API host, port 11434) breaks once the API is on the
  NAS; it needs its own fix.
- Follow-up: server-side previews on the NAS can open only files on the NAS.
- Follow-up: a second worker for the development stack on MasterMind (its
  own Compose project and env file), so tests do not feed the NAS.

## Resulting changes
- **version-stamp**: images stamped with `VERSION` and commit (build
  arguments); `GET /version` with version, commit and protocol; the worker
  checks the protocol at start and on claims; the web client shows the
  versions and warns on a protocol mismatch.
- **registry-deploy**: Compose files take image names and tags from the
  environment; a release script builds and pushes tagged images on
  MasterMind; `deploy nas [tag]` with backup, pull, restart, version check
  and rollback; README section for the NAS setup.
- **move-to-nas**: one-time move of the metadata database and the Qdrant
  collection from MasterMind to the NAS, then the worker and clients point
  at the NAS and `LOSEME_LLM_URL` at MasterMind; RAM measured on the NAS.
