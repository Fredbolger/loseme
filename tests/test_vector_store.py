"""
test_vector_store.py — InMemoryVectorStore unit tests.

No Qdrant, no network.  Tests the store used in CI and the fallback store
used in tests throughout the project.
"""
import math
import hashlib
from pathlib import Path

import pytest

from storage.vector_db.in_memory import InMemoryVectorStore
from loseme_core.document_models import Chunk
from loseme_core.ids import make_chunk_id, make_logical_document_part_id, make_source_instance_id
from loseme_core.domain import EmbeddingOutput


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

DIM = 8  # tiny dimension for speed


def _vec(*values) -> EmbeddingOutput:
    """Build an EmbeddingOutput with a dense vector from the given floats."""
    return EmbeddingOutput(dense=list(values))


def _unit(values) -> EmbeddingOutput:
    """Normalise a list of floats to unit length, return EmbeddingOutput."""
    mag = math.sqrt(sum(v * v for v in values))
    return EmbeddingOutput(dense=[v / mag for v in values])


def _make_chunk(idx: int = 0, text: str = "chunk text") -> Chunk:
    sid = make_source_instance_id("filesystem", "dev1", Path("/tmp"))
    doc_id = make_logical_document_part_id(sid, f"filesystem:/tmp/doc{idx}.txt")
    cid = make_chunk_id(doc_id, hashlib.sha256(text.encode()).hexdigest(), idx)
    return Chunk(
        id=cid,
        source_type="filesystem",
        source_path=f"/tmp/doc{idx}.txt",
        text=text,
        document_part_id=doc_id,
        device_id="dev1",
        unit_locator=f"filesystem:/tmp/doc{idx}.txt",
        index=idx,
        metadata={"char_len": len(text)},
    )


def _store() -> InMemoryVectorStore:
    return InMemoryVectorStore(dimension=DIM)


# ===========================================================================
# Construction
# ===========================================================================

class TestConstruction:

    def test_empty_on_creation(self):
        store = _store()
        results = store.search(EmbeddingOutput(dense=[0.0] * DIM), top_k=10)
        assert results == []

    def test_dimension_reported_correctly(self):
        store = InMemoryVectorStore(dimension=16)
        assert store.dimension() == 16


# ===========================================================================
# add / dimension mismatch
# ===========================================================================

class TestAdd:

    def test_add_and_retrieve_via_search(self):
        store = _store()
        chunk = _make_chunk(0, "hello world")
        vec = _unit([1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        store.add(chunk, vec)
        results = store.search(vec, top_k=1)
        assert len(results) == 1
        assert results[0][0].id == chunk.id

    def test_add_wrong_dimension_raises(self):
        store = _store()
        chunk = _make_chunk(0)
        bad_vec = EmbeddingOutput(dense=[1.0] * (DIM + 1))
        with pytest.raises(ValueError):
            store.add(chunk, bad_vec)

    def test_duplicate_id_replaced(self):
        store = _store()
        chunk = _make_chunk(0, "original")
        vec1 = _unit([1, 0, 0, 0, 0, 0, 0, 0])
        vec2 = _unit([0, 1, 0, 0, 0, 0, 0, 0])
        store.add(chunk, vec1)
        store.add(chunk, vec2)
        # Only one entry should exist
        results = store.search(vec2, top_k=10)
        ids = [r[0].id for r in results]
        assert ids.count(chunk.id) == 1

    def test_multiple_chunks_all_stored(self):
        store = _store()
        chunks = [_make_chunk(i, f"text {i}") for i in range(5)]
        for i, c in enumerate(chunks):
            v = [0.0] * DIM
            v[i % DIM] = 1.0
            store.add(c, EmbeddingOutput(dense=v))
        results = store.search(EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)), top_k=10)
        assert len(results) == 5


# ===========================================================================
# search
# ===========================================================================

class TestSearch:

    def test_top_k_limits_results(self):
        store = _store()
        for i in range(10):
            v = [0.0] * DIM
            v[i % DIM] += 1.0
            store.add(_make_chunk(i, f"t{i}"), EmbeddingOutput(dense=v))
        results = store.search(EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)), top_k=3)
        assert len(results) <= 3

    def test_results_ordered_by_score_descending(self):
        store = _store()
        # chunk0 is perfectly aligned with query; others diverge
        q = [1.0] + [0.0] * (DIM - 1)
        for i in range(4):
            v = [0.0] * DIM
            v[i] = 1.0
            store.add(_make_chunk(i, f"t{i}"), EmbeddingOutput(dense=v))
        results = store.search(EmbeddingOutput(dense=q), top_k=4)
        scores = [r[1] for r in results]
        assert scores == sorted(scores, reverse=True)

    def test_scores_in_cosine_range(self):
        store = _store()
        vecs = [
            [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
            [-1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        ]
        for i, v in enumerate(vecs):
            store.add(_make_chunk(i, f"t{i}"), EmbeddingOutput(dense=v))
        query = EmbeddingOutput(dense=[1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        for _, score in store.search(query, top_k=10):
            assert -1.0 <= score <= 1.0 + 1e-9

    def test_zero_vector_returns_zero_scores(self):
        store = _store()
        store.add(_make_chunk(0), EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)))
        zero = EmbeddingOutput(dense=[0.0] * DIM)
        results = store.search(zero, top_k=1)
        assert results[0][1] == 0.0

    def test_search_wrong_dimension_raises(self):
        store = _store()
        bad = EmbeddingOutput(dense=[1.0] * (DIM + 2))
        with pytest.raises(ValueError):
            store.search(bad, top_k=1)

    def test_exact_match_scores_one(self):
        store = _store()
        v = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        chunk = _make_chunk(0, "exact")
        store.add(chunk, EmbeddingOutput(dense=v))
        results = store.search(EmbeddingOutput(dense=v), top_k=1)
        assert abs(results[0][1] - 1.0) < 1e-6

    def test_top_k_zero_returns_empty(self):
        store = _store()
        store.add(_make_chunk(0), EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)))
        results = store.search(EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)), top_k=0)
        assert results == []


# ===========================================================================
# remove_chunks
# ===========================================================================

class TestRemoveChunks:

    def test_removed_chunk_not_in_results(self):
        store = _store()
        c = _make_chunk(0, "to remove")
        v = EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1))
        store.add(c, v)
        store.remove_chunks([c.id])
        results = store.search(v, top_k=10)
        assert all(r[0].id != c.id for r in results)

    def test_remove_unknown_id_is_noop(self):
        store = _store()
        store.add(_make_chunk(0), EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)))
        store.remove_chunks(["nonexistent-id"])  # must not raise
        assert len(store.search(EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)), top_k=10)) == 1

    def test_remove_subset_leaves_others(self):
        store = _store()
        chunks = [_make_chunk(i, f"t{i}") for i in range(3)]
        for i, c in enumerate(chunks):
            v = [0.0] * DIM; v[i] = 1.0
            store.add(c, EmbeddingOutput(dense=v))
        store.remove_chunks([chunks[0].id])
        results = store.search(EmbeddingOutput(dense=[0.0, 1.0] + [0.0] * (DIM - 2)), top_k=10)
        ids = {r[0].id for r in results}
        assert chunks[0].id not in ids
        assert chunks[1].id in ids


# ===========================================================================
# clear
# ===========================================================================

class TestClear:

    def test_clear_empties_store(self):
        store = _store()
        store.add(_make_chunk(0), EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)))
        store.clear()
        results = store.search(EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)), top_k=10)
        assert results == []

    def test_add_after_clear_works(self):
        store = _store()
        store.add(_make_chunk(0), EmbeddingOutput(dense=[1.0] + [0.0] * (DIM - 1)))
        store.clear()
        c2 = _make_chunk(1, "after clear")
        v = EmbeddingOutput(dense=[0.0, 1.0] + [0.0] * (DIM - 2))
        store.add(c2, v)
        results = store.search(v, top_k=1)
        assert results[0][0].id == c2.id


# ===========================================================================
# QdrantVectorStoreDenseSparse (NO-TICKET.dense-sparse-collection, SEARCH-001)
# Runs against Qdrant's in-memory client: no server needed.
# ===========================================================================

BGE_DIM = 1024


def _basis(*weights) -> list:
    """A 1024-d vector with the given leading components."""
    v = [0.0] * BGE_DIM
    for i, w in enumerate(weights):
        v[i] = w
    return v


def _bge(dense, sparse) -> EmbeddingOutput:
    # colbert_vec is set to show the store ignores it.
    return EmbeddingOutput(dense=dense, sparse=sparse, colbert_vec=[[0.1] * BGE_DIM] * 2)


@pytest.fixture
def ds_store():
    from qdrant_client import QdrantClient
    from storage.vector_db.qdrant_store_dense_sparse import QdrantVectorStoreDenseSparse
    return QdrantVectorStoreDenseSparse(QdrantClient(":memory:"))


class TestDenseSparseStore:

    def test_stores_dense_and_sparse_without_colbert(self, ds_store):
        chunk = _make_chunk(0, "Steuerbescheid")
        point_id = ds_store.add(chunk, _bge(_basis(1.0), {7: 0.4}))
        config = ds_store.client.get_collection(ds_store.collection).config.params
        assert set(config.vectors) == {"dense"}
        assert set(config.sparse_vectors) == {"sparse"}
        (point,) = ds_store.client.retrieve(ds_store.collection, ids=[point_id], with_vectors=True)
        assert set(point.vector) == {"dense", "sparse"}
        assert point.vector["sparse"].indices == [7]
        assert ds_store.retrieve_chunk_by_id(chunk.id).text == "Steuerbescheid"
        assert ds_store.count_chunks() == 1

    def _two_chunks(self, store):
        """A ranks first by dense, B ranks first by sparse; each is second in the other list."""
        a, b = _make_chunk(1, "A"), _make_chunk(2, "B")
        store.add(a, _bge(_basis(1.0), {2: 0.5}))
        store.add(b, _bge(_basis(0.8, 0.6), {1: 1.0, 2: 0.5}))
        query = _bge(_basis(1.0), {1: 1.0, 2: 1.0})
        return a, b, query

    def test_dense_weight_outranks_sparse_weight(self, ds_store):
        a, b, query = self._two_chunks(ds_store)
        ranked = [chunk.id for chunk, _ in ds_store.search(query, top_k=2)]
        assert ranked == [a.id, b.id]

    def test_weights_decide_the_order(self, ds_store):
        # Swapping the weights must swap the order, so the test above is not
        # passing by accident.
        a, b, query = self._two_chunks(ds_store)
        ranked = [chunk.id for chunk, _ in ds_store.search(query, top_k=2, dense_weight=0.3, sparse_weight=0.5)]
        assert ranked == [b.id, a.id]

    def test_dense_search_is_exact(self, ds_store):
        # The in-memory client always searches exactly, so check the request:
        # the dense prefetch must bypass the HNSW index and the int8 copies.
        a, b, query = self._two_chunks(ds_store)
        real = ds_store.client.query_points
        calls = []

        def spy(*args, **kwargs):
            calls.append(kwargs)
            return real(*args, **kwargs)

        ds_store.client.query_points = spy
        ds_store.search(query, top_k=2)
        (dense,) = [p for p in calls[0]["prefetch"] if p.using == "dense"]
        assert dense.params.exact is True
        assert dense.params.quantization.ignore is True

    def test_search_without_sparse_weights_raises(self, ds_store):
        ds_store.add(_make_chunk(0), _bge(_basis(1.0), {3: 0.2}))
        with pytest.raises(ValueError, match="Sparse"):
            ds_store.search(EmbeddingOutput(dense=_basis(1.0), sparse={}), top_k=1)

    def test_remove_chunks(self, ds_store):
        chunk = _make_chunk(0)
        ds_store.add(chunk, _bge(_basis(1.0), {3: 0.2}))
        ds_store.remove_chunks([chunk.id])
        assert ds_store.count_chunks() == 0


class TestBuildDenseSparseStore:

    def test_wiring_builds_dense_sparse_store(self, monkeypatch):
        import wiring
        from qdrant_client import QdrantClient
        from storage.vector_db.qdrant_store_dense_sparse import QdrantVectorStoreDenseSparse
        monkeypatch.setattr(wiring, "VECTOR_STORAGE", "qdrant-dense-sparse")
        monkeypatch.setattr(wiring, "EMBEDDING_MODEL", "bge-m3")
        assert isinstance(wiring.build_vector_store(QdrantClient(":memory:")), QdrantVectorStoreDenseSparse)

    def test_wiring_rejects_dense_sparse_without_bge_m3(self, monkeypatch):
        import wiring
        from qdrant_client import QdrantClient
        monkeypatch.setattr(wiring, "VECTOR_STORAGE", "qdrant-dense-sparse")
        monkeypatch.setattr(wiring, "EMBEDDING_MODEL", "sentence-transformer:all-MiniLM-L6-v2")
        with pytest.raises(ValueError, match="bge-m3"):
            wiring.build_vector_store(QdrantClient(":memory:"))


def test_sparse_conversion_keeps_positive_numeric_keys():
    from storage.vector_db.sparse import to_qdrant_sparse
    vec = to_qdrant_sparse({"5": 0.4, 9: 0.2, "x": 0.9, 3: 0.0, 4: -0.1})
    assert vec.indices == [5, 9]
    assert vec.values == [0.4, 0.2]


# ===========================================================================
# Maintenance tools use the active collection (SEARCH-003)
# ===========================================================================

class TestActiveCollection:

    @pytest.mark.parametrize("mode, expected", [
        ("qdrant", "chunks"),
        ("qdrant-hybrid", "chunks"),
        ("qdrant-dense-sparse", "chunks_dense_sparse"),
    ])
    def test_collection_name_follows_storage_mode(self, monkeypatch, mode, expected):
        import wiring
        monkeypatch.setattr(wiring, "VECTOR_STORAGE", mode)
        assert wiring.vector_collection_name() == expected

    def test_orphan_audit_deletes_only_from_active_collection(self, monkeypatch):
        import types
        import wiring
        from qdrant_client import QdrantClient, models
        from api.app import audit_orphan_chunks

        client = QdrantClient(":memory:")
        for name in ("chunks", "chunks_dense_sparse"):
            client.create_collection(name, vectors_config={
                "dense": models.VectorParams(size=2, distance=models.Distance.COSINE)})
            client.upsert(name, [
                models.PointStruct(id=1, vector={"dense": [1.0, 0.0]},
                                   payload={"document_part_id": "known", "chunk_id": "c1"}),
                models.PointStruct(id=2, vector={"dense": [0.0, 1.0]},
                                   payload={"document_part_id": "orphan", "chunk_id": "c2"}),
            ])
        monkeypatch.setattr(wiring, "VECTOR_STORAGE", "qdrant-dense-sparse")
        monkeypatch.setattr("storage.vector_db.runtime.get_vector_store",
                            lambda: types.SimpleNamespace(client=client))
        monkeypatch.setattr("storage.metadata_db.db.fetch_all",
                            lambda sql, *a: [{"document_part_id": "known"}])

        audit_orphan_chunks.audit(delete=True)

        assert client.count("chunks_dense_sparse").count == 1
        assert client.count("chunks").count == 2
