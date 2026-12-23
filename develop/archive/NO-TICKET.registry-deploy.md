---
ticket: NO-TICKET
title: Release tagged images and deploy them to the NAS
status: archived
archived: 2026-12-23
scope: python
decision: NO-TICKET.nas-deployment
affects: [develop/specs/deployment.md]
supersedes: []
created: 2026-12-23
---

# Release tagged images and deploy them to the NAS

## Motivation
NO-TICKET.nas-deployment chose to build on MasterMind, push tagged images to
the Gitea registry on the NAS and let the NAS pull them. Today every image
is built locally as `:latest`, so nothing on the NAS could pull a specific
version, there is no backup before a deploy and no way back. This change
adds the release and deploy commands; the one-time move of the existing
data follows in move-to-nas.

## Scope
In scope:
- Image names and tags from the environment in the Compose files, so the
  same files build on MasterMind and pull on the NAS.
- A release command on MasterMind: builds the server, web client, ingest
  sidecar and worker images tagged `<VERSION>-<commit>` and pushes all but
  the worker to the registry.
- A deploy command `deploy nas [tag]`: backs up the NAS's data, switches to
  the tag, restarts and waits until `GET /version` reports it; on failure it
  reports and prints the rollback command.
- Rollback by deploying an earlier tag, optionally restoring the backup
  taken before the newer version.
- README section for the one-time NAS setup (SSH access, registry login,
  directory and env files) and for releasing, deploying and rolling back.

Out of scope:
- Moving the existing data from MasterMind to the NAS, pointing worker and
  clients at the NAS, `LOSEME_LLM_URL` (change move-to-nas).
- Pruning old tags in the registry and old images on the NAS (README note:
  Gitea's package cleanup rules and `docker image prune`).
- Pushing the worker image (user, 2026-12-23: it runs only on MasterMind,
  where it is built; this deviates from the decision's "pushes the server,
  worker and web client images").
- Automatic rollback (user, 2026-12-23: report and print the command).
- The `hf_cache` volume: not backed up, the model is downloaded again.

## Delta

### develop/specs/deployment.md (NEW SPEC)

#### Purpose
How a version developed on MasterMind becomes images in the registry and is
deployed to, and rolled back on, the NAS.

#### ADDED

##### DEPLOY-001: A release pushes images tagged with version and commit
A release is made from a checkout without uncommitted changes. It builds
the server, web client, ingest sidecar and embedding worker images stamped
with the root `VERSION` and the commit (VER-001), tags them
`<VERSION>-<commit>` and pushes the server, web client and ingest sidecar
images to the registry. The worker image is tagged only on the machine that
built it.
**Rationale:** the NAS runs exactly the images built and tested on
MasterMind; the worker runs only where it is built (NO-TICKET.nas-deployment,
user 2026-12-23).

**Scenarios:**
- Given a checkout at commit 4d56f41 with `VERSION` 0.12 and no uncommitted changes
  When a release is made
  Then the registry holds the server, web client and ingest sidecar images tagged `0.12-4d56f41`
  And the worker image is tagged `0.12-4d56f41` locally and not pushed.
- Given a checkout with an uncommitted change
  When a release is made
  Then it stops with a message naming the uncommitted files and builds nothing.

##### DEPLOY-002: Deploying to the NAS backs up, switches and checks the version
`deploy nas [tag]` deploys a tag from the registry to the NAS; without a
tag it deploys the tag of the current checkout. It stops with a message,
changing nothing, when the registry lacks the tag. Otherwise it pulls the
images, stops the server stack, backs up the metadata database and the
Qdrant data into a backup named after the time and the tag that was
running, keeps the 5 newest backups, starts the stack with the new tag and
waits until `GET /version` reports the tag's version and commit. If that
does not happen within 5 minutes, it shows the server's last log lines and
the command that rolls back to the previous tag, and fails.
**Rationale:** the data on the NAS must survive a deploy, and database
migrations cannot be undone, so every deploy leaves a backup to return to
(NO-TICKET.nas-deployment).

**Scenarios:**
- Given the NAS runs 0.12-4d56f41 and the registry holds 0.13-9b6f55d
  When `deploy nas 0.13-9b6f55d` runs
  Then a backup named after the time and 0.12-4d56f41 exists before the stack starts again
  And the stack runs 0.13-9b6f55d and `GET /version` reports 0.13 and 9b6f55d.
- Given the registry has no tag 0.13-0000000
  When `deploy nas 0.13-0000000` runs
  Then it stops with a message and the NAS keeps running its tag, without a new backup.
- Given 5 backups on the NAS
  When a deploy makes another
  Then the oldest is deleted and 5 remain.
- Given a tag whose server does not report its version within 5 minutes
  When it is deployed
  Then the command fails, shows the server's last log lines and prints the command that deploys the previous tag with its backup.

##### DEPLOY-003: Rolling back to an earlier tag
Deploying an earlier tag rolls back the images. With the restore option,
the data is also returned to the newest backup taken while that tag was
running, before the stack starts; what was indexed since is lost. Rolling
back makes a backup first, like every deploy.
**Rationale:** a rollback across a database migration needs the data from
before it (NO-TICKET.nas-deployment, accepted risk).

**Scenarios:**
- Given the NAS runs 0.13-9b6f55d, deployed over 0.12-4d56f41 with a backup
  When `deploy nas 0.12-4d56f41 --restore` runs
  Then the metadata database and the Qdrant data are those of that backup
  And `GET /version` reports 0.12 and 4d56f41.
- Given no backup taken while 0.12-4d56f41 was running
  When `deploy nas 0.12-4d56f41 --restore` runs
  Then it stops with a message before changing anything.

## Design
Follows NO-TICKET.nas-deployment (*Decision*: option B; *Resulting
changes*: registry-deploy). Specific to this change:

- **Compose files**: `image:
  ${LOSEME_REGISTRY:-}loseme-server:${LOSEME_TAG:-latest}` (likewise web
  client and ingest sidecar; the worker `loseme-worker:${LOSEME_TAG:-latest}`
  without registry). Unset, everything stays as today (`:latest`, local).
  The unused `core` service (an image nothing is built from) and the
  `depends_on` on it are removed, so the NAS needs no image that is not in
  the registry.
- **`.env.deploy`** on MasterMind (git-ignored, `.env.deploy.example`):
  `LOSEME_REGISTRY` (e.g. `<gitea host>/<owner>/`), `LOSEME_NAS_SSH` (SSH
  host alias), `LOSEME_NAS_DIR` (directory on the NAS, e.g. `/srv/loseme`),
  `LOSEME_NAS_URL` (the server's URL for the version check).
- **`scripts/release`**: refuses a dirty work tree (`git status
  --porcelain`); tag `$(cat VERSION)-$(git rev-parse --short HEAD)`; `docker
  compose build` of the server, client and worker files with
  `LOSEME_COMMIT` and `LOSEME_TAG`; `docker compose push` of server, client
  and ingest sidecar; prints the tag.
- **`scripts/deploy nas [tag] [--restore]`** on MasterMind: default tag from
  the checkout; checks the tag in the registry (`docker manifest inspect`);
  copies `docker-compose.server.yml`, `docker-compose.client.yml` and
  `scripts/nas-host.sh` to `LOSEME_NAS_DIR` (`scp`), then runs `nas-host.sh
  deploy <tag> [--restore]` there over SSH.
- **`scripts/nas-host.sh`** on the NAS, the only logic that runs there:
  `docker compose pull` of the tag; stops the stack; backs up the volumes
  `metadata` and `qdrant_data` as one `tar.gz` per deploy in
  `backups/<UTC time>-<running tag>.tar.gz` through a throwaway container
  (both services stopped, so the copy is consistent; about 1 GB with the
  live collection); keeps the 5 newest; with `--restore` unpacks the newest
  backup of the target tag into the volumes; writes `LOSEME_TAG` into the
  NAS's `.env`; `up -d`; polls `GET /version` every 5 s for 5 minutes. The
  NAS's Compose project name is fixed to `loseme` in its `.env`, so volume
  names do not depend on the directory.
- **NAS directory**: `docker-compose.*.yml` and `nas-host.sh` (copied by
  every deploy), `.env` (`COMPOSE_PROJECT_NAME`, `LOSEME_REGISTRY`,
  `LOSEME_TAG`, `LOSEME_HOST_ROOT`), `.env.server`, `.env.client` (created
  once by hand from the examples), `backups/`.
- **Tests**: `tests/test_deploy_scripts.py` runs the three scripts in a
  temporary git repository and NAS directory with fake `docker`, `ssh` and
  `scp` on `PATH` that log their calls and answer `/version`; it checks the
  order (backup before start), the tag written, the refusals, the pruning
  to 5 and the timeout message.

Alternatives considered:
- One `deploy` that also releases: a deploy of an already pushed tag
  (rollback) would rebuild; release and deploy stay separate, deploy
  defaults to the checkout's tag.
- Qdrant snapshots through its API instead of a volume copy: consistent
  while running, but restoring needs the API as well; with the stack
  stopped for the switch anyway, one archive of both volumes is simpler.
- A separate NAS Compose file without `build:` sections: a second copy of
  every service definition to keep in sync; the same files with image names
  from the environment serve both machines.
- Logic in `deploy` over many SSH calls: harder to test and fails halfway
  when the connection drops; one script on the NAS does the switch.

## Milestones

### M1: Tagged images and release (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] The Compose files take image registry and tag from `LOSEME_REGISTRY` and `LOSEME_TAG`, default to the local `:latest` images, and have no `core` service; `docker compose config` of each file shows `loseme-server:latest` without and `<registry>loseme-server:0.12-<commit>` with the variables (DEPLOY-001)
- [x] `scripts/release` refuses a checkout with uncommitted changes and builds nothing; covered by `tests/test_deploy_scripts.py` (DEPLOY-001)
- [x] On the dev machine, `scripts/release` against a local registry (`registry:2` on `localhost:5000`) pushes the server, web client and ingest sidecar images tagged `0.12-<commit>`; the registry's tag lists show them, and the worker is tagged `0.12-<commit>` locally but absent from the registry (DEPLOY-001)

**Implementation Details:**
- Compose files: `image: ${LOSEME_REGISTRY:-}loseme-server:${LOSEME_TAG:-latest}`,
  likewise `loseme-client-npm` and `loseme-ingest-sidecar`; the worker
  `loseme-worker:${LOSEME_TAG:-latest}` without registry. The `core`
  service and the `depends_on` on it are gone from the server and client
  files.
- `scripts/release` reads `.env.deploy` (template `.env.deploy.example`),
  adds a missing trailing slash to `LOSEME_REGISTRY`, refuses when `git
  status --porcelain` lists anything (untracked files too, since they could
  end up in an image), builds server, client and worker files with
  `LOSEME_COMMIT` and `LOSEME_TAG`, pushes server and client files, and
  prints the tag on its last line.
- `tests/test_deploy_scripts.py` (in the unit list): 4 release tests with a
  fake `docker` (refusal, the exact build and push calls, the trailing
  slash, a missing registry) and 3 tests of `docker compose config
  --images` for all three files; all 7 fail or error without the change.
  Unit suite 414 passed.
- Real release on the dev machine from 3b01798 against `registry:2` on
  `localhost:5000` (empty `.env.client` and `.env.worker` created for the
  build, removed afterwards): tag `0.12-3b01798`; the registry's catalog
  lists `loseme-server`, `loseme-client-npm` and `loseme-ingest-sidecar`,
  each with that tag, and not `loseme-worker`, which exists locally as
  `loseme-worker:0.12-3b01798`. Compressed sizes: server 751 MB, web client
  246 MB, ingest sidecar 195 MB. Registry and images removed afterwards.

### M2: Deploy, backup and rollback (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `deploy nas <tag>` backs up both volumes before starting the new tag, names the backup after the time and the running tag, writes the tag into the NAS's `.env` and succeeds once `/version` reports it; covered by `tests/test_deploy_scripts.py` (DEPLOY-002)
- [x] A tag missing from the registry stops the deploy before anything on the NAS changes; covered by tests (DEPLOY-002)
- [x] With 5 backups, a deploy leaves the 5 newest; covered by tests (DEPLOY-002)
- [x] When `/version` does not report the tag in time, the deploy fails, shows the server's last log lines and prints `scripts/deploy nas <previous tag> --restore`; covered by tests (DEPLOY-002)
- [x] `--restore` unpacks the newest backup of the target tag before the start, and stops without changes when there is none; covered by tests (DEPLOY-003)
- [x] README: one-time NAS setup (SSH key and host alias, user in the `docker` group, registry login on both machines, NAS directory with `.env`, `.env.server`, `.env.client`), release, deploy, rollback, pruning old tags

**Implementation Details:**
- `scripts/deploy` checks the three pushed images with `docker manifest
  inspect --insecure` (without `--insecure` the check reported existing
  tags on a plain-HTTP registry as missing; HTTPS is still tried first),
  copies both Compose files and `scripts/nas-host.sh` with `scp`, runs the
  helper over `ssh`, and prints `LOSEME_NAS_URL/version` if set.
- `scripts/nas-host.sh` runs Compose with both files as one project (name
  from `COMPOSE_PROJECT_NAME` in the NAS's `.env`, default `loseme`), backs
  up with `alpine tar czf` of `<project>_metadata` and
  `<project>_qdrant_data` mounted read-only, restores by emptying both
  volumes and unpacking. A first deploy (no `LOSEME_TAG` in `.env`) makes
  no backup. Wait, poll interval, backups kept and the version URL can be
  overridden (`LOSEME_DEPLOY_WAIT_SECONDS`, `LOSEME_DEPLOY_POLL_SECONDS`,
  `LOSEME_KEEP_BACKUPS`, `LOSEME_VERSION_URL`), used by the tests.
- 9 deploy tests in `tests/test_deploy_scripts.py` run `scripts/deploy`
  end to end with fake `docker`, `ssh` (runs the command locally), `scp`
  (copies into a local NAS directory) and `curl`: order pull < down <
  backup < up, backup name, tag in `.env` with other lines kept, default
  tag, missing tag, pruning to 5, timeout with log lines and rollback
  command, first deploy, restore order backup < restore < up with the
  newest matching backup, restore without backup, rollback without
  restore. All 9 error without the scripts. Unit suite 423 passed.
- The real `tar` commands were run on throwaway Docker volumes: the
  restore brought back the backed-up database, removed a file added after
  the backup and kept dotfiles.
- README section "Releasing and Deploying to the NAS" (written at the
  user's request while M1 was building).
- During the NAS setup (2026-12-23): `LOSEME_BACKUP_DIR` in the NAS's
  `.env` puts the backups elsewhere (the user's backup disk), default
  `backups/` in the deploy directory; covered by a test (fails without the
  change). README: OpenMediaVault's `_ssh` group, users without home
  directory, copying MasterMind's `.env.server`. `.env.server.example`
  now lists `qdrant-dense-sparse` (it still called `qdrant-hybrid`
  required for bge-m3).
- First release on MasterMind failed with `invalid reference format`:
  `LOSEME_REGISTRY` held `https://…`. `scripts/release` and
  `scripts/deploy` now drop a leading `http://` or `https://`;
  `nas-host.sh` stops before changing anything when the NAS's `.env` has
  one (Compose reads that file directly). 3 tests, failing without the
  change.
- Ports 3000 and 3001 are taken on the NAS by other services: the client
  Compose file publishes `${LOSEME_CLIENT_PORT:-3000}` and
  `${LOSEME_SIDECAR_PORT:-3001}`, set in the NAS's `.env`; a test checks
  both defaults and overrides (fails without the change).
- Gitea is behind Cloudflare, which rejected layer uploads with 413 (body
  limit). The registry is used over the LAN instead: MasterMind pushes to
  the NAS's address with an `insecure-registries` entry, the NAS pulls from
  `localhost`; `--insecure` in the deploy's manifest check covers it.
- First deploy stopped with `sed: can't read .env`: the env files on the
  NAS were root's. `nas-host.sh` now checks that `.env`, `.env.server`
  and `.env.client` are readable and names the file otherwise, before
  changing anything; a test covers it (fails without the change).

### M3: First deploy to the NAS (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] Following the README, the NAS is set up and `scripts/release` then `scripts/deploy nas` on MasterMind bring up server, Qdrant, web client and ingest sidecar there; `curl <NAS>:8000/version` reports the released version and commit (DEPLOY-001, DEPLOY-002) (manual)
- [x] A second release deployed over the first leaves a backup named after the first tag; `scripts/deploy nas <first tag> --restore` brings back the first tag and a source added in between is gone (DEPLOY-002, DEPLOY-003) (manual)

**Implementation Details:**
- 2026-12-23, user on MasterMind and the NAS (OpenMediaVault VM): Forgejo
  registry on the LAN at port 3030 (MasterMind pushes to the NAS's address
  with an `insecure-registries` entry, the NAS pulls from `localhost`),
  deploy user `loseme` (in `_ssh` and `docker`, home directory created by
  hand), deploy directory on the Docker disk, backups on the backup disk
  (`LOSEME_BACKUP_DIR`), web client on port 3100 and sidecar on 3101
  (3000 and 3001 are taken).
- First deploy: `scripts/release` pushed `0.12-d707d1a`, `scripts/deploy
  nas` ended with `deployed 0.12-d707d1a: {"version":"0.12","commit":"d707d1a","protocol":1}`,
  the same answer from MasterMind.
- Second release deployed over it, a filesystem source added and scanned
  (no worker serves the NAS yet, so its parts waited), then `scripts/deploy
  nas 0.12-d707d1a --restore`: the source was gone (user).
- Problems met on the way, each fixed in M2 (see there): `https://` in
  `LOSEME_REGISTRY`, Cloudflare's upload limit, taken ports, root-owned
  env files.
- Found: the dashboard's "+ Add Filesystem Source" button uses colour
  classes the theme lacks and renders as plain text; the empty state says
  sources are added from the CLI. Pre-existing; ROADMAP *Later*.

## Follow-ups

## Open questions
