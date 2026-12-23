"""
Compare search variants on the eval set in one run
(experiment for NO-TICKET.dense-sparse-collection, M4).

    python -m scripts.eval_variants [--cpu-only] [--rerankers MODEL,MODEL] [--rerank-pool 30]

Every query is embedded once; each variant then searches with the same
embedding, so the variants differ only in retrieval, fusion and reranking.
Latency per variant is search (+ rerank) time, without query embedding,
which is reported once.

Variants:
- hybrid-colbert   today's `qdrant-hybrid` search on `chunks` (reference)
- ds-*             searches on `chunks_dense_sparse` with different fusion
                   weights, fusion methods and pool sizes
- *+dedup          the same, keeping only the best chunk per document part
- *+rerank:<model> the fused pool reranked by a cross-encoder on chunk text

Read-only: nothing is written to Qdrant or the metadata database. Reports go
to stdout and, with --output, to a JSON file (git-ignored under eval/reports).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Sequence

from scripts.eval_search import (
    DEFAULT_K, DEFAULT_SET, aggregate_ranks, detect_device, first_match_rank,
    force_cpu_only, latency_stats, load_eval_set, EvalSetError,
)

HYBRID = "chunks"
DENSE_SPARSE = "chunks_dense_sparse"
PAYLOAD = ["source_path", "document_part_id", "text"]

Search = Callable[[object, str, int], list]   # (embedding, query text, k) -> payloads


def dedupe_by_document(payloads: Sequence[dict]) -> list[dict]:
    """Keep the first (best-ranked) chunk of each document part, in order."""
    seen: set = set()
    out = []
    for p in payloads:
        key = p.get("document_part_id") or p.get("source_path")
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def rerank(query: str, payloads: Sequence[dict], score: Callable[[list], Sequence[float]]) -> list[dict]:
    """Order payloads by a cross-encoder score of (query, chunk text), best first."""
    if not payloads:
        return []
    scores = score([(query, p.get("text", "")) for p in payloads])
    order = sorted(range(len(payloads)), key=lambda i: -float(scores[i]))
    return [payloads[i] for i in order]


def load_cross_encoder(name: str, device: str, batch_size: int = 16,
                       max_length: int = 512, int8: bool = False) -> Callable[[list], list[float]]:
    """A cross-encoder scorer for (query, text) pairs, loaded with plain transformers.

    Not via sentence_transformers: in the server image it imports torchvision,
    whose version does not match torch.
    """
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    model = AutoModelForSequenceClassification.from_pretrained(name, trust_remote_code=True)
    model = model.to(device).eval()
    if device != "cpu":
        model = model.half()
    elif int8:
        # Dynamic int8 quantization of the linear layers: CPU only.
        model = torch.ao.quantization.quantize_dynamic(model, {torch.nn.Linear}, dtype=torch.qint8)

    def score(pairs: list) -> list[float]:
        scores: list[float] = []
        with torch.no_grad():
            for start in range(0, len(pairs), batch_size):
                batch = pairs[start:start + batch_size]
                enc = tokenizer([q for q, _ in batch], [t for _, t in batch], padding=True,
                                truncation=True, max_length=max_length, return_tensors="pt").to(device)
                scores.extend(model(**enc).logits.view(-1).float().cpu().tolist())
        return scores

    return score


def _qdrant_variants(client) -> dict[str, Callable[..., Search]]:
    from qdrant_client import models
    from storage.vector_db.sparse import to_qdrant_sparse

    def prefetches(emb, pool, dense_params=None):
        return [
            models.Prefetch(query=to_qdrant_sparse(emb.sparse), using="sparse", limit=pool),
            models.Prefetch(query=list(emb.dense), using="dense", limit=pool, params=dense_params),
        ]

    def fused(collection, fusion, pool=None, dense_params=None):
        def search(emb, query, limit):
            p = pool or max(3 * limit, 100)
            hits = client.query_points(collection, prefetch=prefetches(emb, p, dense_params), query=fusion,
                                       with_payload=PAYLOAD, limit=limit)
            return [h.payload for h in hits.points]
        return search

    def single(collection, using):
        def search(emb, query, limit):
            q = to_qdrant_sparse(emb.sparse) if using == "sparse" else list(emb.dense)
            hits = client.query_points(collection, query=q, using=using, with_payload=PAYLOAD, limit=limit)
            return [h.payload for h in hits.points]
        return search

    def hybrid_colbert(emb, query, limit):
        p = max(3 * limit, 100)
        hits = client.query_points(
            HYBRID,
            prefetch=[models.Prefetch(prefetch=prefetches(emb, p),
                                      query=models.RrfQuery(rrf=models.Rrf(weights=[0.3, 0.5])),
                                      limit=p)],
            query=emb.colbert_vec, using="colbert", with_payload=PAYLOAD, limit=limit)
        return [h.payload for h in hits.points]

    def rrf(sparse_w, dense_w):
        return models.RrfQuery(rrf=models.Rrf(weights=[sparse_w, dense_w]))

    return {
        "hybrid-colbert": hybrid_colbert,
        "ds-rrf-s0.3-d0.5 (current)": fused(DENSE_SPARSE, rrf(0.3, 0.5)),
        # Dense search without the approximate HNSW index (all points, int8
        # quantization not used), and with a wider HNSW search.
        "ds-rrf-s0.3-d0.5 (current) exact": fused(
            DENSE_SPARSE, rrf(0.3, 0.5),
            dense_params=models.SearchParams(
                exact=True, quantization=models.QuantizationSearchParams(ignore=True))),
        "ds-rrf-s0.3-d0.5 (current) ef512": fused(
            DENSE_SPARSE, rrf(0.3, 0.5), dense_params=models.SearchParams(hnsw_ef=512)),
        "ds-rrf-equal": fused(DENSE_SPARSE, models.FusionQuery(fusion=models.Fusion.RRF)),
        "ds-rrf-s0.2-d0.8": fused(DENSE_SPARSE, rrf(0.2, 0.8)),
        "ds-rrf-s0.5-d0.3": fused(DENSE_SPARSE, rrf(0.5, 0.3)),
        "ds-rrf-s0.1-d0.9": fused(DENSE_SPARSE, rrf(0.1, 0.9)),
        "ds-dbsf": fused(DENSE_SPARSE, models.FusionQuery(fusion=models.Fusion.DBSF)),
        "ds-rrf-current-pool30": fused(DENSE_SPARSE, rrf(0.3, 0.5), pool=30),
        "ds-rrf-current-pool300": fused(DENSE_SPARSE, rrf(0.3, 0.5), pool=300),
        "ds-dense-only": single(DENSE_SPARSE, "dense"),
        "ds-sparse-only": single(DENSE_SPARSE, "sparse"),
    }


def build_variants(client, rerankers: Sequence[str], rerank_pools: Sequence[int], device: str,
                   max_length: int = 512, int8: bool = False) -> dict[str, Search]:
    base = _qdrant_variants(client)
    variants: dict[str, Search] = dict(base)
    for name in ("hybrid-colbert", "ds-rrf-s0.3-d0.5 (current)", "ds-rrf-s0.3-d0.5 (current) exact",
                 "ds-rrf-s0.3-d0.5 (current) ef512", "ds-rrf-s0.1-d0.9", "ds-dense-only", "ds-dbsf"):
        variants[f"{name}+dedup"] = lambda emb, q, k, s=base[name]: dedupe_by_document(s(emb, q, 5 * k))[:k]
    if rerankers:
        current = base["ds-rrf-s0.3-d0.5 (current)"]
        suffix = f"-len{max_length}" + ("-int8" if int8 and device == "cpu" else "")
        for model_name in rerankers:
            print(f"loading reranker {model_name} ...", file=sys.stderr)
            score = load_cross_encoder(model_name, device, max_length=max_length, int8=int8)
            short = model_name.split("/")[-1]
            for pool in rerank_pools:
                variants[f"ds+rerank:{short}@{pool}{suffix}+dedup"] = (
                    lambda emb, q, k, sc=score, n=pool:
                        dedupe_by_document(rerank(q, current(emb, q, n), sc))[:k])
    return variants


def run(queries, variants: dict[str, Search], embed, k: int) -> dict:
    embeddings, embed_times = [], []
    embed(queries[0].query)  # warm-up
    for q in queries:
        t = time.perf_counter()
        embeddings.append(embed(q.query))
        embed_times.append(time.perf_counter() - t)

    results = {}
    for name, search in variants.items():
        search(embeddings[0], queries[0].query, k)  # warm-up
        ranks, times, per_query = [], [], {}
        for q, emb in zip(queries, embeddings):
            t = time.perf_counter()
            payloads = search(emb, q.query, k)
            times.append(time.perf_counter() - t)
            paths = [p.get("source_path") for p in payloads[:k]]
            rank = first_match_rank(paths, q.expected, k)
            ranks.append(rank)
            per_query[q.id] = rank
        results[name] = {**aggregate_ranks(ranks, k), **latency_stats(times), "ranks": per_query}
    return {"embed": latency_stats(embed_times), "variants": results}


def format_table(report: dict, k: int, reference: str = "hybrid-colbert") -> str:
    ref = report["variants"].get(reference, {}).get("ranks", {})
    lines = [f"query embedding: p50 {report['embed']['latency_p50_ms']:.0f} ms",
             f"{'variant':38} {'hit@1':>6} {'hit@5':>6} {'hit@10':>6} {'mrr':>6} {'p50 ms':>7}  vs {reference} (hit@{k})"]
    for name, r in report["variants"].items():
        lost = [q for q, rank in ref.items() if rank is not None and r["ranks"].get(q) is None]
        gained = [q for q, rank in ref.items() if rank is None and r["ranks"].get(q) is not None]
        diff = ("" if name == reference else
                f"lost {', '.join(lost) or '-'}; gained {', '.join(gained) or '-'}")
        lines.append(f"{name:38} {r['hit@1']:6.3f} {r['hit@5']:6.3f} {r['hit@10']:6.3f} "
                     f"{r[f'mrr@{k}']:6.3f} {r['latency_p50_ms']:7.0f}  {diff}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.eval_variants",
                                     description="Compare search variants on the eval set.")
    parser.add_argument("--set", type=Path, default=DEFAULT_SET)
    parser.add_argument("--k", type=int, default=DEFAULT_K)
    parser.add_argument("--cpu-only", action="store_true")
    parser.add_argument("--rerankers", default="",
                        help="comma-separated cross-encoder models, e.g. BAAI/bge-reranker-v2-m3")
    parser.add_argument("--rerank-pools", default="30",
                        help="comma-separated pool sizes to rerank, one variant each (default 30)")
    parser.add_argument("--rerank-max-length", type=int, default=512,
                        help="max tokens per (query, chunk) pair for the reranker (default 512)")
    parser.add_argument("--int8", action="store_true",
                        help="quantize rerankers to int8 (CPU only)")
    parser.add_argument("--only", default="",
                        help="comma-separated substrings; run only variants whose name contains one")
    parser.add_argument("--output", type=Path, help="also write the full report as JSON")
    args = parser.parse_args(argv)

    if args.cpu_only:
        force_cpu_only()
    try:
        queries = load_eval_set(args.set)
    except (OSError, EvalSetError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    from qdrant_client import QdrantClient
    from storage.vector_db.runtime import get_embedding_provider

    device = "cpu" if args.cpu_only else detect_device()
    client = QdrantClient(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"), timeout=120)
    rerankers = [m.strip() for m in args.rerankers.split(",") if m.strip()]
    pools = [int(p) for p in args.rerank_pools.split(",") if p.strip()]
    variants = build_variants(client, rerankers, pools, "cpu" if device == "cpu" else "cuda",
                              max_length=args.rerank_max_length, int8=args.int8)
    only = [o.strip() for o in args.only.split(",") if o.strip()]
    if only:
        variants = {n: v for n, v in variants.items() if n == "hybrid-colbert" or any(o in n for o in only)}
    report = run(queries, variants, get_embedding_provider().embed_query, args.k)
    report.update(device=device, k=args.k, query_count=len(queries),
                  rerank_pools=pools, timestamp=datetime.now().isoformat(timespec="seconds"))

    import torch
    print(f"{len(queries)} queries, k={args.k}, device={device}, torch threads={torch.get_num_threads()}")
    print(format_table(report, args.k))
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"report written to {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
