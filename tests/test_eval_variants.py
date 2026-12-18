"""
Search-variant experiment (NO-TICKET.dense-sparse-collection, M4).

Pure helpers, plus one run of every Qdrant variant against Qdrant's
in-memory client: no server, no model.
"""
import uuid

import pytest
from qdrant_client import QdrantClient, models

from loseme_core.domain import EmbeddingOutput
from scripts.eval_search import parse_eval_set
from scripts.eval_variants import (
    build_variants, dedupe_by_document, format_table, rerank, run,
)

DIM = 1024


def test_dedupe_keeps_best_chunk_per_document():
    payloads = [
        {"document_part_id": "a", "source_path": "/a"},
        {"document_part_id": "a", "source_path": "/a"},
        {"document_part_id": "b", "source_path": "/b"},
        {"document_part_id": "a", "source_path": "/a"},
    ]
    assert [p["document_part_id"] for p in dedupe_by_document(payloads)] == ["a", "b"]


def test_rerank_orders_by_score():
    payloads = [{"text": "low"}, {"text": "high"}, {"text": "mid"}]
    score = lambda pairs: [{"low": 0.1, "high": 0.9, "mid": 0.5}[text] for _, text in pairs]
    assert [p["text"] for p in rerank("q", payloads, score)] == ["high", "mid", "low"]


def _dense(i):
    v = [0.0] * DIM
    v[i] = 1.0
    return v


@pytest.fixture
def client():
    """Both collections with the same 4 chunks; chunk i is the best dense match for dimension i."""
    c = QdrantClient(":memory:")
    c.create_collection("chunks", vectors_config={
        "dense": models.VectorParams(size=DIM, distance=models.Distance.COSINE),
        "colbert": models.VectorParams(size=DIM, distance=models.Distance.COSINE,
                                       multivector_config=models.MultiVectorConfig(
                                           comparator=models.MultiVectorComparator.MAX_SIM)),
    }, sparse_vectors_config={"sparse": models.SparseVectorParams()})
    c.create_collection("chunks_dense_sparse", vectors_config={
        "dense": models.VectorParams(size=DIM, distance=models.Distance.COSINE),
    }, sparse_vectors_config={"sparse": models.SparseVectorParams()})
    for i in range(4):
        payload = {"source_path": f"/docs/{i}.txt", "document_part_id": f"part-{i}", "text": f"text {i}"}
        sparse = models.SparseVector(indices=[i], values=[1.0])
        pid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"c{i}"))
        c.upsert("chunks", [models.PointStruct(
            id=pid, vector={"dense": _dense(i), "sparse": sparse, "colbert": [_dense(i)]}, payload=payload)])
        c.upsert("chunks_dense_sparse", [models.PointStruct(
            id=pid, vector={"dense": _dense(i), "sparse": sparse}, payload=payload)])
    return c


def test_every_variant_runs_and_finds_the_expected_chunk(client):
    queries = parse_eval_set({"queries": [
        {"id": "q1", "query": "one", "expected": ["/docs/1.txt"], "lang": "en"},
        {"id": "q2", "query": "two", "expected": ["/docs/2.txt"], "lang": "de"},
    ]})
    by_text = {"one": 1, "two": 2}

    def embed(text):
        i = by_text.get(text, 1)
        return EmbeddingOutput(dense=_dense(i), sparse={i: 1.0}, colbert_vec=[_dense(i)])

    variants = build_variants(client, rerankers=[], rerank_pools=[30], device="cpu")
    report = run(queries, variants, embed, k=3)

    assert "hybrid-colbert" in report["variants"]
    for name, result in report["variants"].items():
        assert result["hit@1"] == 1.0, name
    table = format_table(report, 3)
    assert "ds-dbsf+dedup" in table and "query embedding" in table
