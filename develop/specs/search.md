# Search

## Purpose
How the server stores chunk vectors and ranks chunks for a search query,
and where the web client can send searches from. This spec covers the
BGE-M3 storage modes. The living spec of the whole
search capability (sessions, cache, chat) follows with the living-specs work.

## Requirements

### SEARCH-001: Dense and sparse retrieval without per-token vectors
With the vector storage mode `qdrant-dense-sparse`, the server stores for
each chunk one dense vector and one sparse vector from BGE-M3, and no
per-token (ColBERT) vectors. A vector search for `n` chunks runs a dense and
a sparse nearest-neighbour search over a pool of `max(3 × n, 100)` chunks
each. It fuses both result lists by weighted reciprocal rank fusion (dense
weight 0.5, sparse weight 0.3) and returns the best `n` chunks of the fused
list. The dense search is exact: it compares the query with every stored
dense vector at full precision, so its results do not depend on how the
approximate index was built.
**Rationale:** per-token vectors made up nearly all of the storage; see
NO-TICKET.vector-storage-size.

**Scenarios:**
- Given the mode `qdrant-dense-sparse` and an indexed chunk
  When its vectors are stored
  Then the collection holds a dense and a sparse vector for it and no per-token vectors.
- Given chunk A ranked first by the dense search and chunk B ranked first by the sparse search
  When the results are fused
  Then A ranks above B (dense weight 0.5 > sparse weight 0.3).
- Given a query whose embedding has no sparse weights
  When it is searched
  Then the search fails with an error instead of returning dense-only results.

### SEARCH-002: Migrating vectors from the hybrid collection
An operator can copy all chunks of the hybrid collection into the
dense-sparse collection without computing embeddings. Each copied chunk keeps
its point ID, its dense and sparse vectors, and its payload. The hybrid
collection is not changed. Running the migration again copies the chunks
again and creates no duplicates. A migration that was interrupted can be
resumed and goes on from where it stopped. At the end the command reports
how many chunks each collection holds.

**Scenarios:**
- Given a hybrid collection with 3 chunks
  When the migration runs
  Then the dense-sparse collection holds the same 3 point IDs with identical dense vectors, sparse vectors and payloads
  And the hybrid collection still holds its 3 chunks with their ColBERT vectors.
- Given a completed migration
  When it runs again
  Then the dense-sparse collection still holds 3 chunks.
- Given a migration interrupted after the first batch
  When it is resumed
  Then it continues after that batch and ends with all chunks copied.

### SEARCH-003: Maintenance tools use the active collection
The orphan audit, the chunker repair and the chunk statistics read and
change the collection of the configured storage mode: `chunks` for `qdrant`
and `qdrant-hybrid`, `chunks_dense_sparse` for `qdrant-dense-sparse`.

**Scenarios:**
- Given the mode `qdrant-dense-sparse`
  When the orphan audit runs with `--delete`
  Then it deletes orphan points from `chunks_dense_sparse` and leaves `chunks` unchanged.

### SEARCH-004: One result per document part
A search returns for each document part only its best-ranked chunk. It ranks
a pool of `5 × top_k` chunks in the configured storage mode, keeps the first
chunk of each document part in rank order, and returns up to `top_k` of them.
Fewer than `top_k` results come back when the pool holds fewer document
parts. This applies to `POST /search` and `POST /search/chat` in every
storage mode.
**Rationale:** several chunks of one document otherwise take up the top
ranks; keeping one per document recovered a query lost without ColBERT
(NO-TICKET.dense-sparse-collection).

**Scenarios:**
- Given chunks ranked c1 (part P), c2 (part P), c3 (part Q), c4 (part R)
  When a search runs with `top_k` 2
  Then it returns c1 and c3.
- Given a pool holding only chunks of part P
  When a search runs with `top_k` 5
  Then it returns one result, the best chunk of P.

### SEARCH-005: Searching from the web client over plain HTTP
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

### SEARCH-006: Search runs without a GPU
The server needs no GPU. It embeds each search query on its CPU with the
configured embedding model, the model the stored document vectors were made
with. With BGE-M3 and the storage mode `qdrant-dense-sparse`, the median
search over the evaluation set takes less than 1 second.
**Rationale:** the always-on server has no GPU; queries must be embedded
with the documents' model or the vectors do not match
(NO-TICKET.three-tier-split, NO-TICKET.vector-storage-size).

**Scenarios:**
- Given the server container started without a GPU, with BGE-M3 and `qdrant-dense-sparse`
  When the evaluation set is run against it
  Then hit@1/5/10 and MRR@10 equal those of the latest report, and the median latency is below 1 second.

## History
- NO-TICKET.dense-sparse-collection: Dense and sparse vector collection without ColBERT (SEARCH-001, SEARCH-002, SEARCH-003, SEARCH-004)
- NO-TICKET.client-ids-over-http: Web client search works over plain HTTP (SEARCH-005)
- NO-TICKET.cpu-query-server: Server without document embedding and GPU (SEARCH-006)
