"""Leased embedding queue (NO-TICKET.embedding-leases).

M1: leases in the queue (QUEUE-001, QUEUE-002), run completion (RUNS-002),
migration 014. Runs against a real SQLite file through the production
db helpers, with the schema built by init_db() and its migrations.
"""
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

T0 = datetime(2026, 12, 20, 12, 0, 0)


@pytest.fixture
def db(tmp_path):
    with patch("storage.metadata_db.db.DB_PATH", tmp_path / "metadata.db"):
        from storage.metadata_db.db import init_db
        init_db()
        yield tmp_path / "metadata.db"


def _add_run(run_id, status="running", stop_requested=0, is_discovering=1):
    from storage.metadata_db.db import execute
    execute(
        "INSERT INTO indexing_runs (id, celery_task_id, source_type, scope_json, status, "
        "started_at, updated_at, stop_requested, is_discovering) VALUES (?, '0', 'filesystem', ?, ?, ?, ?, ?, ?)",
        (run_id, json.dumps({"type": "filesystem", "directories": ["/data"]}), status,
         T0.isoformat(), T0.isoformat(), stop_requested, is_discovering),
    )


def _queue(run_id, part_id, minute=0):
    from storage.metadata_db.document_parts_queue import add_document_part_to_queue
    created = (T0 + timedelta(minutes=minute)).isoformat()
    add_document_part_to_queue({
        "document_part_id": part_id, "checksum": "c-" + part_id, "source_type": "filesystem",
        "source_instance_id": "src", "device_id": "dev", "source_path": f"/data/{part_id}.txt",
        "metadata_json": {"k": "v"}, "unit_locator": f"filesystem:/data/{part_id}.txt",
        "content_type": "text/plain", "extractor_name": "plaintext", "extractor_version": "1.0",
        "created_at": created, "updated_at": created, "text": "text of " + part_id,
        "scope_json": {"type": "filesystem"},
    }, run_id)


def _rows():
    from storage.metadata_db.db import fetch_all
    return {r["document_part_id"]: dict(r) for r in fetch_all("SELECT * FROM document_parts_queue")}


def _claim(limit=16, lease_seconds=600, now=T0):
    from storage.metadata_db.document_parts_queue import claim_document_parts
    return claim_document_parts(limit, lease_seconds, now=now)


# --- QUEUE-001 ---------------------------------------------------------------

class TestClaim:

    def test_oldest_first_each_part_once(self, db):
        _add_run("r1")
        _queue("r1", "p1", minute=0)
        _queue("r1", "p2", minute=1)
        first = _claim(limit=1)
        assert [p["document_part_id"] for p in first] == ["p1"]
        assert first[0]["lease_token"]
        assert first[0]["lease_expires_at"] == "2026-12-20T12:10:00.000000"
        assert first[0]["text"] == "text of p1" and first[0]["metadata_json"] == {"k": "v"}
        assert [p["document_part_id"] for p in _claim(limit=1)] == ["p2"]
        assert _claim(limit=1) == []

    def test_limit_and_distinct_tokens(self, db):
        _add_run("r1")
        for i in range(5):
            _queue("r1", f"p{i}", minute=i)
        parts = _claim(limit=3)
        assert [p["document_part_id"] for p in parts] == ["p0", "p1", "p2"]
        assert len({p["lease_token"] for p in parts}) == 3

    def test_concurrent_claims_get_a_part_once(self, db):
        _add_run("r1")
        _queue("r1", "only")
        got, errors = [], []
        barrier = threading.Barrier(8)

        def worker():
            try:
                barrier.wait()
                got.extend(p["document_part_id"] for p in _claim(limit=1))
            except Exception as e:  # pragma: no cover - reported below
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not errors
        assert got == ["only"]

    def test_runs_asked_to_stop_or_not_running_are_skipped(self, db):
        _add_run("stopped", stop_requested=1)
        _add_run("interrupted", status="interrupted")
        _add_run("ok")
        _queue("stopped", "a", minute=0)
        _queue("interrupted", "b", minute=1)
        _queue("ok", "c", minute=2)
        assert [p["document_part_id"] for p in _claim()] == ["c"]

    def test_loop_claim_skips_parts_leased_elsewhere(self, db):
        from storage.metadata_db.document_parts_queue import get_next_document_part_from_queue
        _add_run("r1")
        _queue("r1", "p1", minute=0)
        _queue("r1", "p2", minute=1)
        _claim(limit=1)  # a worker holds p1
        part = get_next_document_part_from_queue("r1", now=T0)
        assert part["document_part_id"] == "p2" and part["lease_token"]
        assert get_next_document_part_from_queue("r1", now=T0) is None


# --- QUEUE-002 ---------------------------------------------------------------

class TestExpiry:

    def test_expired_lease_is_handed_out_again_with_new_token(self, db):
        _add_run("r1")
        _queue("r1", "p")
        (first,) = _claim(lease_seconds=30, now=T0)
        assert _claim(now=T0 + timedelta(seconds=29)) == []
        (again,) = _claim(lease_seconds=30, now=T0 + timedelta(seconds=31))
        assert again["document_part_id"] == "p"
        assert again["lease_token"] != first["lease_token"]
        assert again["lease_count"] == 2

    def test_third_expired_lease_marks_part_failed(self, db):
        from storage.metadata_db.document_parts_queue import count_open_parts
        _add_run("r1")
        _queue("r1", "p")
        now = T0
        for _ in range(3):
            assert len(_claim(lease_seconds=30, now=now)) == 1
            now += timedelta(seconds=31)
        assert _claim(lease_seconds=30, now=now) == []
        row = _rows()["p"]
        assert row["state"] == "failed" and row["lease_token"] is None
        assert count_open_parts("r1") == 0


# --- RUNS-002 ----------------------------------------------------------------

@pytest.fixture
def runs_route(db):
    """The runs route module, imported with model builders patched (the
    ingest module builds chunker, embedder and store at import time)."""
    from pipeline.embeddings.dummy import DummyEmbeddingProvider
    from storage.vector_db.in_memory import InMemoryVectorStore
    store = InMemoryVectorStore(dimension=8)
    with patch("wiring.build_embedding_provider", return_value=DummyEmbeddingProvider(dimension=8)), \
         patch("storage.vector_db.runtime.get_vector_store", return_value=store):
        import api.app.routes.runs as runs
        yield runs


def _status(run_id):
    from storage.metadata_db.indexing_runs import load_run_by_id
    return load_run_by_id(run_id).status


class TestRunCompletion:

    def test_leased_part_keeps_run_open_until_processed(self, runs_route):
        from api.app.run_completion import complete_run_if_done
        from storage.metadata_db.document_parts_queue import remove_document_part_from_queue
        _add_run("r1", is_discovering=0)
        _queue("r1", "p")
        (part,) = _claim()
        assert complete_run_if_done("r1") is False
        assert _status("r1") == "running"
        remove_document_part_from_queue("r1", "p", part["lease_token"])
        assert complete_run_if_done("r1") is True
        assert _status("r1") == "completed"

    def test_loop_waits_for_leased_part_then_completes(self, runs_route):
        # The server's loop finds nothing to claim while a worker holds the
        # last part; it must not complete the run then (RUNS-002).
        _add_run("r1", is_discovering=0)
        _queue("r1", "p")
        # Leased by the real clock: the loop claims with it, so a lease from
        # the fixed T0 would already have expired.
        (part,) = _claim(now=datetime.utcnow())
        sleeps = []

        def fake_sleep(seconds):
            sleeps.append(seconds)
            assert _status("r1") == "running"
            # the worker's result arrives: the part leaves the queue
            from storage.metadata_db.document_parts_queue import remove_document_part_from_queue
            remove_document_part_from_queue("r1", "p", part["lease_token"])

        with patch.object(runs_route.time, "sleep", fake_sleep):
            runs_route.run_indexing_process("r1")
        assert sleeps == [1.0]
        assert _status("r1") == "completed"

    def test_discovery_stop_completes_run_without_parts(self, runs_route):
        _add_run("r1")
        runs_route.mark_discovering_stopped("r1")
        assert _status("r1") == "completed"

    def test_discovery_stop_keeps_run_with_pending_parts(self, runs_route):
        _add_run("r1")
        _queue("r1", "p")
        runs_route.mark_discovering_stopped("r1")
        assert _status("r1") == "running"

    def test_failed_parts_do_not_hold_run_open(self, runs_route):
        from api.app.run_completion import complete_run_if_done
        _add_run("r1", is_discovering=0)
        _queue("r1", "p")
        now = T0
        for _ in range(4):
            _claim(lease_seconds=30, now=now)
            now += timedelta(seconds=31)
        assert _rows()["p"]["state"] == "failed"
        assert complete_run_if_done("r1") is True


# --- Migration 014 -----------------------------------------------------------

def test_migration_014_adds_lease_columns_to_existing_rows(tmp_path):
    import importlib.util
    from pathlib import Path
    path = Path(__file__).parents[1] / "server/storage/metadata_db/migrations/014_queue_leases.py"
    spec = importlib.util.spec_from_file_location("m014", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    conn = sqlite3.connect(tmp_path / "old.db")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE indexing_runs (id TEXT PRIMARY KEY, status TEXT NOT NULL);
        CREATE TABLE document_parts_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
            document_part_id TEXT NOT NULL, created_at TEXT NOT NULL);
        INSERT INTO indexing_runs VALUES ('r1', 'running');
        INSERT INTO document_parts_queue (run_id, document_part_id, created_at) VALUES ('r1', 'p', 'x');
    """)
    module.run(conn)
    module.run(conn)  # idempotent
    row = conn.execute("SELECT * FROM document_parts_queue").fetchone()
    assert (row["state"], row["lease_token"], row["lease_expires_at"], row["lease_count"]) == ("pending", None, None, 0)
    assert conn.execute("SELECT force_reprocess FROM indexing_runs").fetchone()[0] == 0


# --- M2: POST /embedding/claim (QUEUE-001, QUEUE-003, QUEUE-004) -------------

SERVER = {"model": "bge-m3", "chunker": {"name": "simple", "version": "1.0"}}
CLAIM = {"model": "bge-m3", "chunker": {"name": "simple", "version": "1.0"}}


@pytest.fixture
def api(db):
    """The full app through FastAPI's test client, model builders patched
    (as in test_api_integration.py); the server identity is fixed."""
    from fastapi.testclient import TestClient
    from pipeline.embeddings.dummy import DummyEmbeddingProvider
    from storage.vector_db.in_memory import InMemoryVectorStore
    embedder = DummyEmbeddingProvider(dimension=8)
    store = InMemoryVectorStore(dimension=8)
    with patch("storage.vector_db.runtime.get_vector_store", return_value=store), \
         patch("storage.vector_db.runtime.get_embedding_provider", return_value=embedder), \
         patch("wiring.build_embedding_provider", return_value=embedder), \
         patch("loseme_core.config.VECTOR_STORAGE", "qdrant"):
        from api.app.main import app
        with patch("api.app.routes.embedding.server_identity", return_value=SERVER):
            client = TestClient(app)
            client.store = store  # the vector store the results route writes to
            yield client


def _index_part(part_id, checksum):
    """A document part that is already indexed (row in document_parts)."""
    from storage.metadata_db.db import execute
    execute(
        "INSERT INTO document_parts (document_part_id, checksum, source_type, source_instance_id, "
        "device_id, source_path, metadata_json, extractor_name, extractor_version, created_at, updated_at) "
        "VALUES (?, ?, 'filesystem', 'src', 'dev', ?, '{}', 'plaintext', '1.0', ?, ?)",
        (part_id, checksum, f"/data/{part_id}.txt", T0.isoformat(), T0.isoformat()),
    )


def _indexed_count(run_id):
    from storage.metadata_db.indexing_runs import load_run_by_id
    return load_run_by_id(run_id).indexed_document_count


class TestClaimRoute:

    def test_returns_leased_parts_with_all_fields(self, api):
        _add_run("r1")
        _queue("r1", "p1", minute=0)
        _queue("r1", "p2", minute=1)
        resp = api.post("/embedding/claim", json={**CLAIM, "limit": 1, "lease_seconds": 60})
        assert resp.status_code == 200
        (part,) = resp.json()["parts"]
        assert part["document_part_id"] == "p1" and part["run_id"] == "r1"
        assert part["lease_token"] and part["lease_expires_at"]
        assert part["text"] == "text of p1"
        assert part["metadata_json"] == {"k": "v"}
        assert part["scope_json"] == {"type": "filesystem"}
        for key in ("checksum", "source_type", "source_instance_id", "device_id", "source_path",
                    "unit_locator", "content_type", "extractor_name", "extractor_version",
                    "created_at", "updated_at"):
            assert part[key] is not None, key
        again = api.post("/embedding/claim", json={**CLAIM, "limit": 5}).json()["parts"]
        assert [p["document_part_id"] for p in again] == ["p2"]

    def test_limit_and_lease_bounds_are_validated(self, api):
        assert api.post("/embedding/claim", json={**CLAIM, "limit": 0}).status_code == 422
        assert api.post("/embedding/claim", json={**CLAIM, "limit": 257}).status_code == 422
        assert api.post("/embedding/claim", json={**CLAIM, "lease_seconds": 29}).status_code == 422
        assert api.post("/embedding/claim", json={**CLAIM, "lease_seconds": 3601}).status_code == 422

    @pytest.mark.parametrize("change", [
        {"model": "nomic"},
        {"chunker": {"name": "semantic", "version": "1.0"}},
        {"chunker": {"name": "simple", "version": "2.0"}},
    ])
    def test_model_or_chunker_mismatch_is_409_and_leases_nothing(self, api, change):
        _add_run("r1")
        _queue("r1", "p1")
        resp = api.post("/embedding/claim", json={**CLAIM, **change})
        assert resp.status_code == 409
        assert resp.json()["server"] == SERVER
        assert _rows()["p1"]["state"] == "pending"

    def test_unchanged_indexed_part_is_skipped(self, api):
        _add_run("r1")
        _index_part("p1", "c-p1")   # same checksum and extractor as queued
        _queue("r1", "p1", minute=0)
        _queue("r1", "p2", minute=1)
        parts = api.post("/embedding/claim", json={**CLAIM, "limit": 1}).json()["parts"]
        assert [p["document_part_id"] for p in parts] == ["p2"]  # p1 skipped, limit refilled
        assert "p1" not in _rows()
        assert _indexed_count("r1") == 1

    def test_changed_part_is_handed_out(self, api):
        _add_run("r1")
        _index_part("p1", "old-checksum")
        _queue("r1", "p1")
        parts = api.post("/embedding/claim", json=CLAIM).json()["parts"]
        assert [p["document_part_id"] for p in parts] == ["p1"]

    def test_forced_run_hands_out_unchanged_part(self, api):
        from storage.metadata_db.indexing_runs import set_force_reprocess
        _add_run("r1")
        set_force_reprocess("r1", True)
        _index_part("p1", "c-p1")
        _queue("r1", "p1")
        parts = api.post("/embedding/claim", json=CLAIM).json()["parts"]
        assert [p["document_part_id"] for p in parts] == ["p1"]
        assert _indexed_count("r1") == 0

    def test_start_indexing_stores_the_force_flag(self, api):
        from storage.metadata_db.indexing_runs import get_force_reprocess
        _add_run("r1")
        with patch("api.app.routes.runs.run_indexing_process"):
            api.post("/runs/start_indexing/r1", params={"force_reprocess": True})
        assert get_force_reprocess("r1") is True

    def test_skipping_the_last_part_completes_the_run(self, api):
        _add_run("r1", is_discovering=0)
        _index_part("p1", "c-p1")
        _queue("r1", "p1")
        assert api.post("/embedding/claim", json=CLAIM).json()["parts"] == []
        assert _status("r1") == "completed"

    def test_claim_requires_the_api_key(self, api):
        with patch("api.app.core.auth._API_KEY", "secret-for-test"):
            assert api.post("/embedding/claim", json=CLAIM).status_code == 401
            ok = api.post("/embedding/claim", json=CLAIM, headers={"X-API-Key": "secret-for-test"})
            assert ok.status_code == 200

    # QUEUE-007 (NO-TICKET.gpu-embedding-worker M1)
    def test_claim_names_vectors_for_dense_sparse(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        with patch("loseme_core.config.VECTOR_STORAGE", "qdrant-dense-sparse"):
            body = api.post("/embedding/claim", json=CLAIM).json()
        assert [p["document_part_id"] for p in body["parts"]] == ["p1"]
        assert body["vectors"] == {"dense": 1024, "sparse": True, "colbert": False}

    def test_claim_names_vectors_without_parts_for_hybrid(self, api):
        # The dummy provider of the fixture has dimension 8.
        with patch("loseme_core.config.VECTOR_STORAGE", "qdrant-hybrid"):
            body = api.post("/embedding/claim", json=CLAIM).json()
        assert body["parts"] == []
        assert body["vectors"] == {"dense": 8, "sparse": True, "colbert": True}


# --- M3: POST /embedding/results (QUEUE-005, QUEUE-003, RUNS-002) ------------

def _vec(seed, size=8):
    return [float(seed + 1)] + [0.0] * (size - 1)


def _chunk(chunk_id, index, dense=None, sparse=None):
    return {"id": chunk_id, "text": "text " + chunk_id, "index": index,
            "unit_locator": "loc", "metadata": {"page": index},
            "dense": dense if dense is not None else _vec(index),
            "sparse": sparse, "colbert": None}


def _result(part_id, token, chunks):
    return {**CLAIM, "parts": [{"document_part_id": part_id, "lease_token": token, "chunks": chunks}]}


def _claim_one(api, at=None, lease_seconds=600):
    """Claim through the route, optionally at a fixed time."""
    if at is None:
        (part,) = api.post("/embedding/claim", json={**CLAIM, "lease_seconds": lease_seconds}).json()["parts"]
        return part["lease_token"]
    with patch("storage.metadata_db.document_parts_queue._utcnow", return_value=at):
        (part,) = api.post("/embedding/claim", json={**CLAIM, "lease_seconds": lease_seconds}).json()["parts"]
    return part["lease_token"]


def _stored_ids(api):
    return sorted(chunk.id for chunk, _ in api.store._data)


def _chunk_ids(part_id):
    from storage.metadata_db.document_parts import get_document_part_by_id
    return get_document_part_by_id(part_id)["chunk_ids"]


class TestResultsRoute:

    def test_result_replaces_old_chunks_and_completes_the_part(self, api):
        from loseme_core.models import Chunk
        from storage.metadata_db.document_parts import mark_document_part_processed
        _add_run("r1")
        _index_part("p1", "old-checksum")
        for i, cid in enumerate(["C1", "C2"]):
            api.store.add(Chunk(id=cid, source_type="filesystem", source_path="/data/p1.txt",
                                document_part_id="p1", device_id="dev", unit_locator="loc", index=i), _vec(i))
        mark_document_part_processed("p1", "older-run", chunk_ids=["C1", "C2"])
        _queue("r1", "p1")
        token = _claim_one(api)

        with patch.object(api.store, "remove_chunks", wraps=api.store.remove_chunks) as remove:
            resp = api.post("/embedding/results",
                            json=_result("p1", token, [_chunk("D1", 0), _chunk("D2", 1), _chunk("D3", 2)]))
        assert resp.status_code == 200
        assert resp.json() == {"accepted": ["p1"], "refused": []}
        # a list of IDs: the Qdrant stores would iterate a JSON string per character
        remove.assert_called_once_with(chunk_ids=["C1", "C2"])
        assert _stored_ids(api) == ["D1", "D2", "D3"]
        assert json.loads(_chunk_ids("p1")) == ["D1", "D2", "D3"]
        stored = {c.id: c for c, _ in api.store._data}
        assert stored["D2"].source_path == "/data/p1.txt" and stored["D2"].metadata == {"page": 1}
        assert _indexed_count("r1") == 1
        assert "p1" not in _rows()

    def test_part_with_zero_chunks_is_accepted(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        token = _claim_one(api)
        assert api.post("/embedding/results", json=_result("p1", token, [])).json()["accepted"] == ["p1"]
        assert "p1" not in _rows()

    def test_stale_token_is_refused_and_stores_nothing(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        t1 = _claim_one(api, at=T0, lease_seconds=30)
        t2 = _claim_one(api, at=T0 + timedelta(seconds=31), lease_seconds=30)
        assert t1 != t2

        resp = api.post("/embedding/results", json=_result("p1", t1, [_chunk("D1", 0)])).json()
        assert resp["accepted"] == []
        assert resp["refused"] == [{"document_part_id": "p1", "reason": "stale lease token"}]
        assert _stored_ids(api) == []
        assert _rows()["p1"]["lease_token"] == t2 and _indexed_count("r1") == 0

        assert api.post("/embedding/results", json=_result("p1", t2, [_chunk("D1", 0)])).json()["accepted"] == ["p1"]

    def test_result_after_expiry_without_new_claim_is_accepted(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        token = _claim_one(api, at=T0, lease_seconds=30)  # long expired by the real clock
        resp = api.post("/embedding/results", json=_result("p1", token, [_chunk("D1", 0)])).json()
        assert resp["accepted"] == ["p1"]
        assert _stored_ids(api) == ["D1"]

    @pytest.mark.parametrize("chunk, reason", [
        (_chunk("D1", 0, dense=_vec(0, 1024), sparse=None), "sparse vector missing"),
        (_chunk("D1", 0, dense=_vec(0, 8), sparse={"17": 0.4}), "dense size 8, expected 1024"),
        (_chunk("D1", 0, dense=[], sparse={"17": 0.4}), "dense vector missing"),
    ])
    def test_dense_sparse_mode_refuses_incomplete_vectors(self, api, chunk, reason):
        _add_run("r1")
        _queue("r1", "p1")
        token = _claim_one(api)
        good = _chunk("D0", 1, dense=_vec(1, 1024), sparse={"5": 0.2})
        with patch("loseme_core.config.VECTOR_STORAGE", "qdrant-dense-sparse"):
            resp = api.post("/embedding/results", json=_result("p1", token, [good, chunk])).json()
        assert resp["accepted"] == []
        (refusal,) = resp["refused"]
        assert refusal["document_part_id"] == "p1" and reason in refusal["reason"]
        assert _stored_ids(api) == []
        row = _rows()["p1"]
        assert row["state"] == "leased" and row["lease_token"] == token
        assert _indexed_count("r1") == 0

    @pytest.mark.parametrize("change", [
        {"model": "nomic"},
        {"chunker": {"name": "simple", "version": "2.0"}},
    ])
    def test_model_or_chunker_mismatch_is_409_and_stores_nothing(self, api, change):
        _add_run("r1")
        _queue("r1", "p1")
        token = _claim_one(api)
        resp = api.post("/embedding/results", json={**_result("p1", token, [_chunk("D1", 0)]), **change})
        assert resp.status_code == 409
        assert resp.json()["server"] == SERVER
        assert _stored_ids(api) == []
        assert _rows()["p1"]["lease_token"] == token

    def test_result_for_last_part_completes_the_run(self, api):
        _add_run("r1", is_discovering=0)
        _queue("r1", "p1")
        token = _claim_one(api)
        assert _status("r1") == "running"
        api.post("/embedding/results", json=_result("p1", token, [_chunk("D1", 0)]))
        assert _status("r1") == "completed"

    def test_results_require_the_api_key(self, api):
        with patch("api.app.core.auth._API_KEY", "secret-for-test"):
            assert api.post("/embedding/results", json={**CLAIM, "parts": []}).status_code == 401
