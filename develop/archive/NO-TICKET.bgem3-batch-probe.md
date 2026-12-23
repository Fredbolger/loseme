---
ticket: NO-TICKET
title: BGE-M3 encodes single texts without the batch-size probe
status: archived
scope: python
affects: []
supersedes: []
created: 2026-12-09
archived: 2026-12-09
---

# BGE-M3 encodes single texts without the batch-size probe

## Motivation
The search baseline of NO-TICKET.search-eval-set measured about 2 s at p50
(p95 4.1 s) per query with `--cpu-only`, against 70 ms with the GPU. That is
twice the 1-second MUST of NO-TICKET.vector-storage-size, before any
reranker, and would make the CPU-only server of the three-tier split
unusable for search.

The cause is in FlagEmbedding 1.3.2, not in the model.
`BGEM3FlagModel.encode_single_device` first runs a probe that finds a batch
size that fits into memory. It repeats the longest input `batch_size` times,
256 by default, and runs the model on it. Only then does it run the real
batch. LoSeMe encodes one text per call, so every query is encoded 257
times. A GPU absorbs this almost for free; a CPU does not.

The same probe runs for every chunk at indexing time (`embed_document`) and
for every sentence the semantic chunker embeds. There the input is up to
512 tokens, so bulk embedding on the GPU very likely loses much of its
throughput to it too.

## Scope
In scope:
- The BGE-M3 provider encodes each text with a batch size equal to the
  number of texts it encodes (one), for queries and documents alike. The
  probe then runs one copy of the text instead of 256.
- A unit test that pins this without loading the model.
- Measuring the effect with the eval script on the GPU machine, CPU-only
  and with the GPU, against the baseline of NO-TICKET.search-eval-set.

Out of scope:
- Removing the probe pass altogether (calling the underlying model
  directly, bypassing `encode`). It would halve the remaining cost again but
  depends on FlagEmbedding internals; revisit if the measurement still
  misses the 1-second MUST.
- Batch embedding of several chunks per call at indexing time.
- Passing the configured device to the model. The provider computes it from
  `LOSEME_USE_CUDA` but never uses it, and FlagEmbedding picks CUDA when it
  is available. Using it would change which device indexing runs on, so it
  needs its own change.
- `POST /search` building a new embedding provider on every request
  (separate change, see NO-TICKET.search-eval-set).
- Other CPU inference tuning: threads, ONNX, int8.

## Delta
None — no behavior change. Embeddings are identical; only the time to
compute them changes.

## Design
`embed_query` and `embed_document` of the BGE-M3 provider pass
`batch_size=1` to `BGEM3FlagModel.encode`. The probe in
`encode_single_device` repeats the input `batch_size` times, so it shrinks
from 256 copies to one. The result does not depend on the batch size: the
probe's output is discarded, and the real pass already ran on one text.

The cost that remains is two forward passes per text (probe and real pass)
instead of 257.

Alternatives considered:
- Setting `batch_size=1` once in the `BGEM3FlagModel` constructor: works the
  same way. Passing it per call keeps it next to the one-text input it
  depends on, so a later batch method can pass its own size.
- Calling the inner model directly without `encode`: rejected for now (see
  Scope).
- Upgrading FlagEmbedding: not checked whether later releases drop the
  probe; an upgrade has a wider blast radius than one argument.

The provider's module imports FlagEmbedding and torch at import time. The
unit test therefore installs a fake `FlagEmbedding` module that records the
`encode` arguments, so it runs in the CI image without the model.

## Milestones

### M1: Encode with batch size one (Status: ✅ DONE)

**Acceptance Criteria:**
- [x] `embed_query` and `embed_document` of the BGE-M3 provider call `encode` with `batch_size=1`; covered by tests in `tests/test_embeddings.py` with a fake `FlagEmbedding` module, which fail without the change
- [x] The provider's output keeps its shape and types (dense vector, sparse weights, ColBERT vectors as numpy arrays); covered by the same tests

**Implementation Details:**
- `server/pipeline/embeddings/bgem3.py`: both `encode` calls pass `batch_size=1`, with a comment on the probe.
- The criterion's "as numpy arrays" is imprecise: `EmbeddingOutput` is a pydantic model that stores lists, with integer sparse keys. The tests check what the provider really returns: a dense vector of 1024, the sparse weights with integer keys, and ColBERT vectors of 1024 per token.
- `tests/test_embeddings.py`: `TestBGEM3EmbeddingProvider`, 4 tests (both methods, parametrized). The fixture puts a fake `FlagEmbedding` module into `sys.modules`, imports the provider module fresh, and removes it again afterwards so no other test sees the fake. torch is still imported for real (it is in the image). Verified non-vacuous: without the fix both batch-size tests fail (`batch_size` missing from the call).
- Tests (dev machine, scratch venv): `run_tests.sh unit` 290 passed. Full suite 374 passed, 19 failed, 1 collection error (`tests/test_search_sessions.py`); without this change 370 passed with the same 19 failures and error, so the 4 new tests are the only difference.

### M2: Measure on the GPU machine (Status: ✅ DONE)
The user runs the eval script on the GPU machine with this change.

**Acceptance Criteria:**
- [x] An eval run with `--cpu-only` and `--compare` against the CPU baseline of NO-TICKET.search-eval-set (`20261209-145821-cpu.json`) shows unchanged hit@1/5/10 and MRR@10, and the latency p50 is recorded in the Implementation Details (manual)
- [x] An eval run with the GPU shows unchanged quality against `20261209-145845-cuda.json`; its latency is recorded (manual)
- [x] The time to embed a fixed text sample before and after the change, on the GPU, is recorded to judge the effect on indexing (manual)

**Implementation Details:**
- Eval runs (user, 2026-12-09, GPU machine, commit `3e4380d`, same 15-query set and 85 283 points as the baseline). Quality is unchanged on both devices: hit@1 0.333, hit@5 0.733, hit@10 0.733, MRR@10 0.486; `--compare` lists no gained or lost hits.

  | Device | p50 before | p50 after | p95 before | p95 after |
  |---|---|---|---|---|
  | `--cpu-only` | 2098 ms | 82 ms | 4121 ms | 98 ms |
  | GPU | 70 ms | 22 ms | 127 ms | 26 ms |

  Reports: `eval/reports/20261209-151806-cpu.json` and `20261209-151817-cuda.json` (git-ignored). CPU latency drops about 25-fold and is now well within the 1-second MUST of NO-TICKET.vector-storage-size, with room for a reranker. Measured on the GPU machine's CPU, not on the Ryzen.
- Indexing (user, 2026-12-09, GPU machine): one chunk of about 500 tokens, `encode` with all three outputs, mean of 10 after a warm-up, in the same container: 3560 ms with the old default `batch_size=256`, 38 ms with `batch_size=1`, about 94 times faster. Before this change every chunk and every semantic-chunker sentence paid the 256-copy probe, so bulk embedding on the GPU was dominated by it.
- The 14:58 baseline runs had read the personal set from `eval/search_eval.example.json` (overwritten locally, never committed). The user moved it to `eval/search_eval.local.json` and restored the example; same queries, so the comparison is exact.

## Follow-ups
- Embed several chunks per `encode` call at indexing time. With the probe gone, one text per call leaves the GPU mostly idle; batching is the next step for the GPU worker of the three-tier split.
- The BGE-M3 provider computes a device from `LOSEME_USE_CUDA` but never passes it to the model; FlagEmbedding picks CUDA whenever it is available. Either use the setting or remove it.

## Open questions
- Does a p50 well below 1 s on the GPU machine's CPU carry over to the
  Ryzen? This can only be measured once the Ryzen runs the server.
