# Vision: LoSeMe

Why this project exists and where it is heading: problem, idea, goals,
non-goals, users and constraints. This is **not** a spec: nothing here is
guaranteed to be implemented. Current behavior is in `develop/specs/`, design
choices in `develop/decisions/`, the roadmap and open work in
`develop/ROADMAP.md`. Maintained by hand; update it when the direction
changes.

## Problem

Personal knowledge is scattered across files, mailboxes and document
archives on several devices. Finding something means remembering its file
name, folder or exact words; cloud search tools would solve this but require
handing private data to a third party.

## Idea

A local semantic memory: index documents, emails and notes by meaning,
leave the originals where they are, and search them in natural language
from any device, with an optional locally generated answer that cites its
sources. All embedding, indexing, search and LLM work runs on the user's own
hardware.

The work is split across three tiers, each sized for what it does:

- **Clients** (laptop, phone): view and search the data, add new documents.
  No heavy computation.
- **Server** (always on, modest hardware): owns the metadata and vector
  databases, answers searches by embedding only the short query, and holds
  newly added documents until the GPU machine is available.
- **GPU machine** (switched on occasionally): does the heavy lifting of
  embedding large batches of chunks and hands the vectors back to the
  server.

## Goals

- Search by meaning across filesystem documents, Thunderbird mail and
  Paperless-ngx archives, with results that open the original.
- Never send document content to external services.
- Index incrementally and resumably: unchanged documents are skipped,
  interrupted runs continue, stale vectors are cleaned up.
- Work across several devices: lightweight clients, an always-on server for
  storage and search, and a GPU machine that only needs to run occasionally.
- Keep search available while the GPU machine is off; documents added in the
  meantime are indexed once it comes back.
- Let the user label documents to build training data for their own models.

## Non-goals

- A cloud or multi-tenant service.
- Replacing the source applications (file manager, mail client, Paperless):
  LoSeMe indexes and links back, it does not edit originals.
- Syncing files between devices; each device's files stay on that device.

## Users

The owner of the data, running LoSeMe at home for themselves (and possibly a
household): searching and adding documents from a laptop or phone, with an
always-on home server and a GPU machine that is switched on when needed.

## Constraints

- Local-first: no cloud API calls during indexing, search or answering.
- Runs in Docker Compose. The server is an amd64 machine (a Ryzen; it used
  to be a Raspberry Pi) without a dedicated GPU, so query embedding and
  search must stay cheap on CPU. Bulk embedding runs on an NVIDIA GPU
  machine that is not always on.
- File content stays on the device that holds it; only metadata and
  extracted text go to the server.
- Licensed under the GNU AGPLv3.
