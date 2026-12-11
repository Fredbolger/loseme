"""
Migration from the hybrid collection to the dense-sparse collection
(NO-TICKET.dense-sparse-collection, SEARCH-002).

Runs against Qdrant's in-memory client: no server, no model.
"""
import uuid

import pytest
from qdrant_client import QdrantClient, models

from scripts.migrate_dense_sparse import main, migrate

SOURCE = "chunks"
TARGET = "chunks_dense_sparse"
DIM = 1024


def _dense(i: int) -> list:
    v = [0.0] * DIM
    v[i] = 1.0
    return v


def _ids(n: int) -> list:
    return [str(uuid.uuid5(uuid.NAMESPACE_URL, f"chunk-{i}")) for i in range(n)]


@pytest.fixture
def client():
    """In-memory Qdrant with a hybrid collection of 3 chunks (dense, sparse, ColBERT)."""
    c = QdrantClient(":memory:")
    c.create_collection(
        SOURCE,
        vectors_config={
            "dense": models.VectorParams(size=DIM, distance=models.Distance.COSINE),
            "colbert": models.VectorParams(
                size=DIM, distance=models.Distance.COSINE,
                multivector_config=models.MultiVectorConfig(comparator=models.MultiVectorComparator.MAX_SIM),
            ),
        },
        sparse_vectors_config={"sparse": models.SparseVectorParams()},
    )
    c.upsert(SOURCE, [
        models.PointStruct(
            id=pid,
            vector={
                "dense": _dense(i),
                "sparse": models.SparseVector(indices=[i, 100 + i], values=[0.5, 0.25]),
                "colbert": [_dense(i), _dense(i + 1)],
            },
            payload={"chunk_id": f"chunk-{i}", "text": f"text {i}", "source_path": f"/d/{i}.txt"},
        )
        for i, pid in enumerate(_ids(3))
    ])
    return c


def _points(c, name):
    points, _ = c.scroll(name, limit=100, with_payload=True, with_vectors=True)
    return {str(p.id): p for p in points}


def test_copies_ids_vectors_and_payloads_and_leaves_source(client, tmp_path):
    migrate(client, batch_size=2, progress_file=tmp_path / "offset", out=lambda _: None)

    source, target = _points(client, SOURCE), _points(client, TARGET)
    assert set(target) == set(_ids(3)) == set(source)
    for pid, t in target.items():
        s = source[pid]
        assert set(t.vector) == {"dense", "sparse"}
        assert t.vector["dense"] == pytest.approx(s.vector["dense"])
        assert t.vector["sparse"].indices == s.vector["sparse"].indices
        assert t.vector["sparse"].values == pytest.approx(s.vector["sparse"].values)
        assert t.payload == s.payload
        # the source keeps its ColBERT vectors
        assert len(s.vector["colbert"]) == 2


def test_rerun_creates_no_duplicates(client, tmp_path):
    for _ in range(2):
        counts = migrate(client, batch_size=2, progress_file=tmp_path / "offset", out=lambda _: None)
    assert counts["target_count"] == 3
    assert client.count(TARGET).count == 3


def test_resume_continues_after_the_last_completed_batch(client, tmp_path, monkeypatch):
    progress = tmp_path / "offset"
    real_upsert = client.upsert
    calls = []

    def failing_upsert(collection_name, points, **kw):
        calls.append([str(p.id) for p in points])
        if len(calls) == 2:
            raise RuntimeError("connection lost")
        return real_upsert(collection_name=collection_name, points=points, **kw)

    monkeypatch.setattr(client, "upsert", failing_upsert)
    with pytest.raises(RuntimeError):
        migrate(client, batch_size=2, progress_file=progress, out=lambda _: None)
    first_batch = calls[0]
    assert client.count(TARGET).count == 2
    assert progress.exists()

    calls.clear()
    monkeypatch.setattr(client, "upsert", lambda collection_name, points, **kw: (
        calls.append([str(p.id) for p in points]),
        real_upsert(collection_name=collection_name, points=points, **kw),
    )[1])
    counts = migrate(client, batch_size=2, progress_file=progress, resume=True, out=lambda _: None)

    # Only the remaining chunk is copied; the first batch is not repeated.
    assert len(calls) == 1 and not set(calls[0]) & set(first_batch)
    assert counts["target_count"] == 3
    assert not progress.exists()


def test_command_prints_both_counts(client, tmp_path, capsys):
    rc = main(["--batch-size", "2", "--progress-file", str(tmp_path / "offset")], client=client)
    out = capsys.readouterr().out
    assert rc == 0
    assert "'chunks': 3 points, 'chunks_dense_sparse': 3 points" in out


def test_missing_source_exits_with_error(tmp_path, capsys):
    rc = main(["--progress-file", str(tmp_path / "offset")], client=QdrantClient(":memory:"))
    assert rc == 2
    assert "does not exist" in capsys.readouterr().err
