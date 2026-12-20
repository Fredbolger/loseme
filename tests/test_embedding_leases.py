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
        (part,) = _claim()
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
