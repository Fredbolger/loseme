"""SEARCH-004: a search returns at most one chunk per document part
(NO-TICKET.dense-sparse-collection, M5)."""
from unittest.mock import MagicMock, patch

import pytest

from loseme_core.document_models import Chunk


def _chunk(chunk_id, part_id):
    return Chunk(
        id=chunk_id, source_type="filesystem",
        source_path=f"/data/{part_id}.pdf", text=chunk_id,
        document_part_id=part_id, device_id="test-device",
        unit_locator=f"filesystem:/data/{part_id}", index=0,
    )


@pytest.fixture
def search_route(tmp_path):
    """The search route module with a fake vector store.

    Importing the route package builds a chunker, embedder and store at
    import time, so the builders are patched first (as in
    test_search_eval.py)."""
    from pipeline.embeddings.dummy import DummyEmbeddingProvider
    embedder = DummyEmbeddingProvider(dimension=384)
    store = MagicMock()
    with patch("storage.metadata_db.db.DB_PATH", tmp_path / "metadata.db"), \
         patch("wiring.build_embedding_provider", return_value=embedder), \
         patch("storage.vector_db.runtime.get_vector_store", return_value=store), \
         patch("storage.vector_db.runtime.get_embedding_provider", return_value=embedder), \
         patch("api.app.routes.search.get_vector_store", return_value=store):
        import api.app.routes.search as route
        yield route, store


def test_keeps_best_chunk_per_document_part(search_route):
    route, store = search_route
    store.search.return_value = [
        (_chunk("c1", "P"), 0.9),
        (_chunk("c2", "P"), 0.8),
        (_chunk("c3", "Q"), 0.7),
        (_chunk("c4", "R"), 0.6),
    ]
    results = route._run_vector_search(object(), top_k=2)
    assert [r["chunk_id"] for r in results] == ["c1", "c3"]


def test_fetches_a_larger_pool_than_top_k(search_route):
    route, store = search_route
    store.search.return_value = []
    route._run_vector_search(object(), top_k=10)
    assert store.search.call_args.kwargs["top_k"] == 10 * route.DEDUP_POOL_FACTOR


def test_returns_fewer_results_when_the_pool_has_fewer_parts(search_route):
    route, store = search_route
    store.search.return_value = [(_chunk("c1", "P"), 0.9), (_chunk("c2", "P"), 0.8)]
    results = route._run_vector_search(object(), top_k=5)
    assert [r["chunk_id"] for r in results] == ["c1"]
