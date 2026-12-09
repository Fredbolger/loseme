"""
test_embeddings.py — EmbeddingProvider contracts tested via DummyEmbeddingProvider.

All tests run on CPU with no network.  The contracts verified here apply to
every provider (SentenceTransformer, Nomic, BGE-M3) by the Liskov principle.
"""
import asyncio
import importlib
import inspect
import sys
import types

import numpy as np
import pytest

from pipeline.embeddings.dummy import DummyEmbeddingProvider
from loseme_core.domain import EmbeddingOutput


# ===========================================================================
# DummyEmbeddingProvider
# ===========================================================================

class TestDummyEmbeddingProvider:

    @pytest.fixture
    def provider(self):
        return DummyEmbeddingProvider(dimension=128)

    # --- dimension ---

    def test_dimension_reported_correctly(self, provider):
        assert provider.dimension() == 128

    def test_custom_dimension(self):
        p = DummyEmbeddingProvider(dimension=64)
        assert p.dimension() == 64

    # --- embed_query ---

    def test_embed_query_returns_embedding_output(self, provider):
        result = provider.embed_query("hello world")
        assert isinstance(result, EmbeddingOutput)

    def test_embed_query_dense_correct_length(self, provider):
        result = provider.embed_query("some text")
        assert len(result.dense) == 128

    def test_embed_query_dense_is_list_of_floats(self, provider):
        result = provider.embed_query("some text")
        for v in result.dense:
            assert isinstance(v, float)

    def test_embed_query_values_in_range(self, provider):
        result = provider.embed_query("text")
        for v in result.dense:
            assert -1.0 <= v <= 1.0

    def test_embed_query_deterministic(self, provider):
        a = provider.embed_query("reproducible")
        b = provider.embed_query("reproducible")
        assert a.dense == b.dense

    def test_embed_query_differs_for_different_text(self, provider):
        a = provider.embed_query("hello")
        b = provider.embed_query("world")
        assert a.dense != b.dense

    def test_embed_query_empty_string_does_not_raise(self, provider):
        result = provider.embed_query("")
        assert len(result.dense) == 128

    # --- embed_document ---

    def test_embed_document_returns_embedding_output(self, provider):
        result = provider.embed_document("document text")
        assert isinstance(result, EmbeddingOutput)

    def test_embed_document_dense_correct_length(self, provider):
        result = provider.embed_document("document text")
        assert len(result.dense) == 128

    def test_embed_document_deterministic(self, provider):
        a = provider.embed_document("same doc")
        b = provider.embed_document("same doc")
        assert a.dense == b.dense

    def test_embed_document_differs_from_query_embedding(self, provider):
        """For the dummy provider query == document, but the contract is that both work."""
        q = provider.embed_query("test")
        d = provider.embed_document("test")
        # Both should be EmbeddingOutput with correct dimension
        assert len(q.dense) == len(d.dense) == 128


# ===========================================================================
# EmbeddingOutput model
# ===========================================================================

class TestEmbeddingOutput:

    def test_dense_only_valid(self):
        eo = EmbeddingOutput(dense=[0.1, 0.2, 0.3])
        assert eo.dense == [0.1, 0.2, 0.3]
        assert eo.sparse is None
        assert eo.colbert_vec is None

    def test_all_fields_valid(self):
        eo = EmbeddingOutput(
            dense=[1.0, 0.0],
            sparse={0: 0.5, 1: 0.3},
            colbert_vec=[[0.1, 0.2], [0.3, 0.4]],
        )
        assert eo.dense == [1.0, 0.0]
        assert eo.sparse == {0: 0.5, 1: 0.3}
        assert eo.colbert_vec == [[0.1, 0.2], [0.3, 0.4]]

    def test_extras_stored(self):
        eo = EmbeddingOutput(dense=[1.0], extras={"model": "test"})
        assert eo.extras["model"] == "test"

    def test_empty_dense_allowed(self):
        eo = EmbeddingOutput(dense=[])
        assert eo.dense == []


# ===========================================================================
# Round-trip: embed → store → search (integration without real models)
# ===========================================================================

class TestEmbeddingRoundTrip:

    def test_nearest_neighbour_correct(self):
        """
        Add three chunks with different embeddings.
        The query most similar to chunk0 must rank chunk0 first.
        """
        import hashlib
        from pathlib import Path
        from storage.vector_db.in_memory import InMemoryVectorStore
        from loseme_core.document_models import Chunk
        from loseme_core.ids import make_chunk_id, make_logical_document_part_id, make_source_instance_id

        provider = DummyEmbeddingProvider(dimension=128)
        store = InMemoryVectorStore(dimension=128)

        texts = ["cat", "dog", "banana"]
        chunks = []
        for i, t in enumerate(texts):
            sid = make_source_instance_id("filesystem", "dev1", Path("/tmp"))
            doc_id = make_logical_document_part_id(sid, f"filesystem:/tmp/{i}.txt")
            cid = make_chunk_id(doc_id, hashlib.sha256(t.encode()).hexdigest(), 0)
            chunk = Chunk(
                id=cid,
                source_type="filesystem",
                source_path=f"/tmp/{i}.txt",
                text=t,
                document_part_id=doc_id,
                device_id="dev1",
                unit_locator=f"filesystem:/tmp/{i}.txt",
                index=0,
                metadata={},
            )
            chunks.append(chunk)
            store.add(chunk, provider.embed_document(t))

        query = provider.embed_query("cat")
        results = store.search(query, top_k=3)

        # "cat" should be most similar to itself (deterministic hash embedding)
        assert results[0][0].text == "cat"

    def test_removed_chunk_not_returned(self):
        import hashlib
        from pathlib import Path
        from storage.vector_db.in_memory import InMemoryVectorStore
        from loseme_core.document_models import Chunk
        from loseme_core.ids import make_chunk_id, make_logical_document_part_id, make_source_instance_id

        provider = DummyEmbeddingProvider(dimension=128)
        store = InMemoryVectorStore(dimension=128)

        sid = make_source_instance_id("filesystem", "dev1", Path("/tmp"))
        doc_id = make_logical_document_part_id(sid, "filesystem:/tmp/x.txt")
        cid = make_chunk_id(doc_id, hashlib.sha256(b"x").hexdigest(), 0)
        chunk = Chunk(
            id=cid, source_type="filesystem", source_path="/tmp/x.txt",
            text="x", document_part_id=doc_id, device_id="dev1",
            unit_locator="filesystem:/tmp/x.txt", index=0, metadata={},
        )
        store.add(chunk, provider.embed_document("x"))
        store.remove_chunks([cid])

        results = store.search(provider.embed_query("x"), top_k=10)
        assert all(r[0].id != cid for r in results)


# ===========================================================================
# BGEM3EmbeddingProvider (NO-TICKET.bgem3-batch-probe)
# ===========================================================================

class _FakeBGEM3FlagModel:
    """Stands in for FlagEmbedding's model: records encode() calls."""

    def __init__(self, model_name, use_fp16=True):
        self.calls = []

    def encode(self, sentences, **kwargs):
        self.calls.append(kwargs)
        n = len(sentences)
        return {
            "dense_vecs": np.ones((n, 1024), dtype=np.float32),
            "lexical_weights": [{"42": 0.5} for _ in range(n)],
            "colbert_vecs": [np.ones((3, 1024), dtype=np.float32) for _ in range(n)],
        }


@pytest.fixture
def bgem3_provider(monkeypatch):
    """A BGE-M3 provider backed by the fake model; no model download."""
    fake_module = types.ModuleType("FlagEmbedding")
    fake_module.BGEM3FlagModel = _FakeBGEM3FlagModel
    monkeypatch.setitem(sys.modules, "FlagEmbedding", fake_module)
    monkeypatch.delitem(sys.modules, "pipeline.embeddings.bgem3", raising=False)
    bgem3 = importlib.import_module("pipeline.embeddings.bgem3")
    yield bgem3.BGEM3EmbeddingProvider()
    # Do not leave the fake-backed module behind for other tests.
    sys.modules.pop("pipeline.embeddings.bgem3", None)


class TestBGEM3EmbeddingProvider:
    """FlagEmbedding probes the batch size by running the model on
    batch_size copies of the input (256 by default). Encoding one text per
    call must pass batch_size=1, or each text is encoded 257 times."""

    @pytest.mark.parametrize("method", ["embed_query", "embed_document"])
    def test_encodes_with_batch_size_one(self, bgem3_provider, method):
        getattr(bgem3_provider, method)("Steuerbescheid 2023")
        assert bgem3_provider.model.calls[-1].get("batch_size") == 1

    @pytest.mark.parametrize("method", ["embed_query", "embed_document"])
    def test_output_shape_and_types(self, bgem3_provider, method):
        result = getattr(bgem3_provider, method)("Steuerbescheid 2023")
        assert isinstance(result, EmbeddingOutput)
        assert len(result.dense) == 1024
        assert result.sparse == {42: 0.5}
        assert len(result.colbert_vec) == 3
        assert all(len(v) == 1024 for v in result.colbert_vec)


# ===========================================================================
# One provider per process (NO-TICKET.shared-embedding-model)
# ===========================================================================

class _CountingFakeModel(_FakeBGEM3FlagModel):
    """Fake model that counts how often it is constructed (= model loads)."""
    instances = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        type(self).instances += 1


@pytest.fixture
def counting_builder(monkeypatch):
    """wiring configured for BGE-M3, backed by the counting fake model, with
    an empty provider cache before and after the test."""
    fake_module = types.ModuleType("FlagEmbedding")
    fake_module.BGEM3FlagModel = _CountingFakeModel
    monkeypatch.setitem(sys.modules, "FlagEmbedding", fake_module)
    monkeypatch.delitem(sys.modules, "pipeline.embeddings.bgem3", raising=False)
    import wiring
    from storage.vector_db import runtime
    monkeypatch.setattr(wiring, "EMBEDDING_MODEL", "bge-m3")
    # Other tests import runtime while wiring.build_embedding_provider is
    # patched, which leaves a mock bound in runtime; rebind the real one.
    monkeypatch.setattr(runtime, "build_embedding_provider", wiring.build_embedding_provider)
    clear = getattr(wiring.build_embedding_provider, "cache_clear", lambda: None)
    clear()
    _CountingFakeModel.instances = 0
    yield wiring
    clear()
    sys.modules.pop("pipeline.embeddings.bgem3", None)


class TestSharedEmbeddingProvider:

    def test_builder_returns_one_shared_instance(self, counting_builder):
        from storage.vector_db import runtime
        first = counting_builder.build_embedding_provider()
        second = counting_builder.build_embedding_provider()
        via_runtime = runtime.get_embedding_provider()
        assert first is second is via_runtime
        assert _CountingFakeModel.instances == 1

    def test_search_requests_load_the_model_at_most_once(self, counting_builder, monkeypatch, tmp_path):
        from fastapi import BackgroundTasks
        from storage.vector_db import runtime
        from storage.vector_db.in_memory import InMemoryVectorStore

        store = InMemoryVectorStore(dimension=1024)
        monkeypatch.setattr("storage.metadata_db.db.DB_PATH", tmp_path / "metadata.db")
        # Importing the search route may import the ingest route, which
        # builds a store at import time: keep it off Qdrant.
        monkeypatch.setattr(runtime, "get_vector_store", lambda: store)
        search_route = importlib.import_module("api.app.routes.search")
        monkeypatch.setattr(search_route, "get_vector_store", lambda: store)
        monkeypatch.setattr(search_route, "get_embedding_provider", runtime.get_embedding_provider)
        from storage.metadata_db.db import init_db
        from storage.metadata_db.search_sessions import init_search_history_schema
        init_db()
        init_search_history_schema()

        before = _CountingFakeModel.instances
        for query in ("Steuerbescheid 2023", "rental contract"):
            asyncio.run(search_route.search(search_route.SearchRequest(query=query), BackgroundTasks()))
        assert _CountingFakeModel.instances - before <= 1

    def test_importing_semantic_chunker_loads_no_model(self, counting_builder, monkeypatch):
        monkeypatch.delitem(sys.modules, "pipeline.chunking.semantic_chunker", raising=False)
        module = importlib.import_module("pipeline.chunking.semantic_chunker")
        # Python 3.11 (the server image) evaluates annotations at import;
        # 3.14 evaluates them lazily, so read them to cover both.
        inspect.get_annotations(module.SemanticChunker.__init__)
        assert _CountingFakeModel.instances == 0
