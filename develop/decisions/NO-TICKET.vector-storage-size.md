---
ticket: NO-TICKET
title: Embedding model and vector storage size
status: accepted
supersedes: []
superseded_by:
yields: [NO-TICKET.search-eval-set, NO-TICKET.dense-sparse-collection]
created: 2026-12-06
decided: 2026-12-06
---

# Embedding model and vector storage size

## Context
The vector database has grown to hundreds of gigabytes very quickly (user,
2026-12-06). Under `NO-TICKET.three-tier-split` the vectors are computed on
an occasionally available GPU machine and sent over the LAN to an always-on
amd64 server without a GPU, which embeds search queries on its CPU and
serves searches. That decision left the model and storage choice open.

How it works today (`server/storage/vector_db/qdrant_store_hybrid.py`,
`server/pipeline/embeddings/bgem3.py`):
- BGE-M3 produces three representations per chunk: a 1024-d dense vector, a
  sparse lexical vector, and ColBERT: one 1024-d vector per token.
- Search fuses sparse and dense results with weighted RRF (prefetch pool of
  `max(3 × top_k, 100)`), then reranks that pool with ColBERT MaxSim. ColBERT
  is used only for this rerank, never for retrieval.
- The collection stores all vectors as float32 with an HNSW index on every
  vector, ColBERT included, and int8 scalar quantization kept in RAM
  (`always_ram: true`). Payloads (incl. chunk text) are on disk.
- A collection snapshot (`chunks_config.json`) shows 63,627 chunks. The
  simple chunker cuts 1,000 characters (≈ 250–300 tokens), so ColBERT
  takes ≈ 1.1 MB per chunk: ≈ 70 GB of float32 plus ≈ 18 GB of int8 copies
  in RAM, before the HNSW graphs. Dense and sparse vectors together are
  ≈ 1 % of that. ColBERT is therefore what grows the database.
- A per-document "centroids" collection (mean of dense vectors) exists but
  no search code reads it; it is small.
- `LOSEME_CROSS_ENCODER_MODEL` (default `cross-encoder/ms-marco-MiniLM-L-6-v2`)
  is configured but unused, so a cross-encoder reranker was once intended.
- Changing only how vectors are stored needs no re-embedding: existing
  dense and sparse vectors can be copied into a new collection on the
  server's CPU. Changing the model means re-embedding everything on the GPU
  machine.

## Criteria
- MUST: vector storage per chunk shrinks by at least an order of magnitude compared with today
- MUST: search quality for the user's own queries does not drop noticeably, checked on a small evaluation set before and after
- MUST: a search, including query embedding and any reranking, runs on the server's CPU fast enough for interactive use
- MUST: works with the pull-based GPU worker of NO-TICKET.three-tier-split
- SHOULD: existing data can be migrated without re-embedding on the GPU machine
- SHOULD: keeps multilingual quality
- SHOULD: small payload per chunk between GPU worker and server
- SHOULD: low implementation effort
- COULD: reversible: richer vectors can be added back later without a full re-embed of everything
- WON'T: change the chunking strategy or chunk size in this decision

## Options

### A: Drop ColBERT, keep BGE-M3 dense + sparse
Search becomes weighted RRF of sparse and dense results without a rerank
step. The GPU worker returns only dense and sparse vectors. Existing data
migrates on the server's CPU by copying dense and sparse vectors into a new
collection and dropping the old one; no re-embedding.

**Pros:**
- storage falls from ≈ 1.1 MB to a few kB per chunk (two orders of magnitude); RAM use for quantized vectors drops accordingly
- smallest payload between GPU worker and server
- simplest search path; query embedding stays one BGE-M3 call on CPU
- low effort, no GPU needed for the migration

**Cons:**
- loses the rerank step; ranking of the top results gets somewhat worse, how much must be measured
- re-adding ColBERT later means re-embedding everything

**Rejected:** as the end state it gives up reranking without need; it survives as the first step of B and as B's fallback if no reranker meets the latency and quality MUSTs.

### B: Drop stored ColBERT, rerank at query time with a cross-encoder
Like A for storage, but the fused dense + sparse pool (e.g. the top 20–50
chunks) is reranked at query time by a cross-encoder running on the
server's CPU, reading the chunk texts already stored in the payload. The
model is configurable (`LOSEME_CROSS_ENCODER_MODEL` exists already); a
multilingual one is needed, from small (≈ 100–300M parameters, a few
hundred milliseconds for 30 pairs on a desktop CPU, to be measured) to
`bge-reranker-v2-m3` (higher quality, slower).

**Pros:**
- same storage and migration benefits as A
- cross-encoders usually rank at least as well as ColBERT MaxSim, because they read query and chunk together
- the rerank model can be swapped or turned off without touching stored vectors (reversible)
- pool size gives a direct knob between latency and quality

**Cons:**
- adds CPU work to every search on the server; latency must be measured on the Ryzen
- one more model to download and keep in memory on the server
- medium effort: reranker wiring, a setting, and the evaluation

### C: Keep ColBERT, store it compactly
Keep the three representations but make ColBERT cheap: no HNSW index on
ColBERT (it is only used for reranking), vectors on disk instead of
quantized copies in RAM, lower precision (float16 or uint8), and token
pooling (merge similar token vectors, factor 2–3). Pooling and precision
can be applied to the stored vectors on the server's CPU.

**Pros:**
- keeps today's search behavior closest
- removing the useless ColBERT HNSW index and the RAM copies is a quick win in any case

**Cons:**
- float16 alone halves storage and uint8 quarters it; only uint8 plus pooling (or binary vectors) reaches the order-of-magnitude MUST, and each step costs some quality
- custom conversion code and a careful migration of tens of gigabytes: high effort
- the GPU worker still sends large payloads

**Rejected:** meets the 10× MUST only with aggressive compression that also costs quality, at the highest effort and with large worker payloads.

### D: Switch to a smaller dense-only multilingual model
Replace BGE-M3 with a small dense model (e.g. a 384-d multilingual E5 or
MiniLM variant), no sparse and no ColBERT.

**Pros:**
- tiny storage and payloads; very cheap query embedding on CPU
- simplest model setup

**Cons:**
- everything must be re-embedded on the GPU machine
- loses lexical (sparse) matching, which helps with names, numbers and rare terms in personal documents
- generally lower retrieval quality than BGE-M3, especially across languages

**Rejected:** needs a full re-embed on the GPU machine and loses lexical matching, for a storage saving B achieves without either.

## Evaluation
MUSTs: A, B and D shrink storage by two orders of magnitude; C reaches 10×
only with uint8 plus token pooling or binary vectors. All four fit the pull
worker. Quality (MUST 2) is unknown for every option until the evaluation
set exists; B is the most likely to hold it, A and C risk a ranking loss, D
the largest loss. Latency (MUST 3) is clearly met by A, C and D; B meets it
only with a small multilingual reranker and a pool of about 20–30 chunks,
which must be measured on the Ryzen.

| Criterion | A: dense + sparse | B: + cross-encoder rerank | C: compact ColBERT | D: small dense model |
|---|---|---|---|---|
| MUST 10× smaller | yes (≈ 100×+) | yes (≈ 100×+) | only with uint8 + pooling | yes |
| MUST quality held | risk: no rerank | likely; measure | some loss per compression step | likely worse |
| MUST ≤ 1 s on CPU | yes | measure; small reranker, pool 20–30 | yes | yes |
| SHOULD migrate without GPU | yes | yes | yes | no: full re-embed |
| SHOULD multilingual | yes | yes, with a multilingual reranker | yes | depends on model |
| SHOULD small payload | yes | yes | no | yes |
| SHOULD low effort | low | medium | high | medium |
| COULD reversible | no | partly: reranker swappable | yes | no |

Trade-off: B costs CPU time per search and a second model on the server,
in exchange for keeping a rerank step that is likely as good as ColBERT at
a hundredth of the storage. A is B without the reranker, so building A
first and adding the reranker second loses nothing; if no multilingual
reranker meets 1 second without hurting quality, A alone remains.

## Open questions

## Decision log
- 2026-12-06: User: criteria are right as drafted.
- 2026-12-06: User: documents and queries are German and English mixed → every model used for embedding or reranking must be multilingual; the configured English `ms-marco-MiniLM` reranker is out.
- 2026-12-06: User: up to about 1 second per search on the CPU server is acceptable → B needs a small multilingual reranker on a pool of about 20–30 chunks, to be measured on the Ryzen.
- 2026-12-06: User: quality is checked with a small evaluation set (about 20–30 real queries with expected documents, hit rate in the top 10) before and after each change.
- 2026-12-06: Server RAM and disk size no longer decide anything: A and B shrink storage far beyond the 10× MUST.
- 2026-12-06: User: chose B; the Ryzen server runs nothing yet, so the evaluation and latency tests run on the GPU machine with the GPU disabled (CPU only) as a stand-in → re-check latency on the Ryzen once it serves searches; keep the old collection until then.

## Decision
**Chosen:** B. It meets the storage MUST by about two orders of magnitude,
migrates on the CPU without the GPU machine, keeps payloads between worker
and server small, and is the option most likely to hold search quality,
because a cross-encoder reranks at least as well as ColBERT MaxSim without
storing anything per token. Its open risk is CPU latency, bounded by the
user's 1-second limit: a small multilingual reranker on a pool of about
20–30 chunks, measured before it is switched on. A was the strongest
alternative; it is B without the reranker, so it is built first anyway and
remains the fallback if no reranker passes the latency and quality checks.

## Consequences
- Positive: the vector database shrinks from hundreds of gigabytes to a few
  gigabytes; RAM use for quantized vectors drops accordingly.
- Positive: the GPU worker of NO-TICKET.three-tier-split returns only dense
  and sparse vectors, so payloads stay small.
- Positive: the reranker model and pool size are settings and can change
  without touching stored vectors.
- Negative: every search costs reranking time on the server's CPU, and the
  server keeps a second model in memory.
- Negative: dropping stored ColBERT is irreversible without re-embedding
  everything; the old collection (or a Qdrant snapshot) is kept until B is
  confirmed on the Ryzen.
- Accepted risk: latency is first measured on the GPU machine's CPU, not on
  the Ryzen; it is re-checked there before the old collection is deleted.
- Follow-up: the unused per-document centroids collection and
  `LOSEME_CROSS_ENCODER_MODEL` default (English-only) are replaced or
  removed as part of the changes below.

## Resulting changes
- NO-TICKET.search-eval-set: an evaluation set of about 20–30 real German/English queries with expected documents, and a script that reports hit rate in the top 10 and search latency, runnable against any server with CPU-only forced
- NO-TICKET.dense-sparse-collection: new collection with dense and sparse vectors only, search by weighted RRF without ColBERT, CPU migration copying existing vectors, old collection kept until confirmed
- NO-TICKET.cpu-reranker: query-time cross-encoder rerank of the fused pool with a configurable multilingual model and pool size, off by default until the evaluation shows it meets quality and the 1-second limit
