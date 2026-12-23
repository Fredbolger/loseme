# Deployment

## Purpose
How a version developed on MasterMind becomes images in the registry and is
deployed to, and rolled back on, the NAS.

## Requirements

### DEPLOY-001: A release pushes images tagged with version and commit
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

### DEPLOY-002: Deploying to the NAS backs up, switches and checks the version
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

### DEPLOY-003: Rolling back to an earlier tag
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

## History
- NO-TICKET.registry-deploy: Release tagged images and deploy them to the NAS (DEPLOY-001, DEPLOY-002, DEPLOY-003)
