"""Embedding backlog (NO-TICKET.pending-embedding-status, M1).

QUEUE-008: GET /embedding/status counts the queued parts by state and
reports the last claim. RUNS-004: /runs/list reports each run's waiting and
failed parts. Through the real app (`api` fixture of test_embedding_leases).
"""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from test_embedding_leases import CLAIM, T0, _add_run, _queue, api, db  # noqa: F401


def _set_state(part_id, state, expires=None):
    from storage.metadata_db.db import execute
    execute(
        "UPDATE document_parts_queue SET state = ?, lease_token = ?, lease_expires_at = ? "
        "WHERE document_part_id = ?",
        (state, "tok-" + part_id if state == "leased" else None, expires, part_id),
    )


def _future(minutes=10):
    return (datetime.utcnow() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.%f")


@pytest.fixture(autouse=True)
def no_claim_yet():
    """Every test starts as after a server start: no claim seen."""
    with patch("api.app.routes.embedding._last_claim_at", None):
        yield


def _backlog(api, **kwargs):
    resp = api.get("/embedding/status", **kwargs)
    assert resp.status_code == 200
    return resp.json()


# --- QUEUE-008 ---------------------------------------------------------------

class TestStatusCounts:

    def test_counts_by_state_as_in_the_scenario(self, api):
        _add_run("running")
        _add_run("interrupted", status="interrupted")
        for i, part in enumerate(["P1", "P2", "P3", "P4"]):
            _queue("running", part, minute=i)
        _queue("interrupted", "P5", minute=5)
        _set_state("P3", "leased", _future())
        _set_state("P4", "failed")
        body = _backlog(api)
        assert {k: body[k] for k in ("waiting", "embedding", "paused", "failed")} == \
            {"waiting": 2, "embedding": 1, "paused": 1, "failed": 1}

    def test_run_asked_to_stop_counts_as_paused(self, api):
        _add_run("stopping", stop_requested=1)
        _queue("stopping", "a")
        body = _backlog(api)
        assert (body["waiting"], body["paused"]) == (0, 1)

    def test_expired_lease_counts_as_waiting_not_embedding(self, api):
        # An expired lease is claimable again (QUEUE-002), so it waits.
        _add_run("r1")
        _queue("r1", "a")
        _set_state("a", "leased", _future(minutes=-1))
        body = _backlog(api)
        assert (body["waiting"], body["embedding"]) == (1, 0)

    def test_empty_queue_is_all_zero(self, api):
        assert _backlog(api) == {"waiting": 0, "embedding": 0, "paused": 0, "failed": 0,
                                 "last_claim_at": None}

    def test_requires_the_api_key(self, api):
        with patch("api.app.core.auth._API_KEY", "secret-for-test"):
            assert api.get("/embedding/status").status_code == 401
            ok = api.get("/embedding/status", headers={"X-API-Key": "secret-for-test"})
            assert ok.status_code == 200


class TestLastClaim:

    def test_null_before_the_first_claim(self, api):
        assert _backlog(api)["last_claim_at"] is None

    def test_set_by_a_claim_without_parts(self, api):
        before = datetime.now(timezone.utc)
        resp = api.post("/embedding/claim", json=CLAIM)
        assert resp.status_code == 200 and resp.json()["parts"] == []
        last = datetime.fromisoformat(_backlog(api)["last_claim_at"])
        assert before <= last <= datetime.now(timezone.utc)

    def test_not_set_by_a_refused_claim(self, api):
        resp = api.post("/embedding/claim", json={**CLAIM, "model": "nomic"})
        assert resp.status_code == 409
        assert _backlog(api)["last_claim_at"] is None


# --- RUNS-004 ----------------------------------------------------------------

class TestRunList:

    def _run(self, api, run_id):
        (run,) = [r for r in api.get("/runs/list").json()["runs"] if r["run_id"] == run_id]
        return run

    def test_waiting_and_failed_parts_per_run(self, api):
        _add_run("r1", is_discovering=0)
        _add_run("other")
        for i, part in enumerate(["a", "b", "c", "d", "e"]):
            _queue("r1", part, minute=i)
        _queue("other", "x")
        _set_state("d", "leased", _future())
        _set_state("e", "failed")
        run = self._run(api, "r1")
        assert (run["waiting_part_count"], run["failed_part_count"]) == (4, 1)
        other = self._run(api, "other")
        assert (other["waiting_part_count"], other["failed_part_count"]) == (1, 0)

    def test_run_without_queued_parts_reports_zero(self, api):
        _add_run("done", status="completed", is_discovering=0)
        run = self._run(api, "done")
        assert (run["waiting_part_count"], run["failed_part_count"]) == (0, 0)


# --- RUNS-005 ----------------------------------------------------------------

def _queued_runs():
    from storage.metadata_db.db import fetch_all
    return sorted(r[0] for r in fetch_all("SELECT run_id FROM document_parts_queue"))


class TestDeletingRuns:

    def test_deleting_a_run_removes_its_queued_parts(self, api):
        _add_run("r1")
        _add_run("r2")
        _queue("r1", "a")
        _queue("r1", "b", minute=1)
        _queue("r2", "c", minute=2)
        assert api.post("/runs/delete/r1").status_code == 200
        assert _queued_runs() == ["r2"]

    def test_clearing_all_runs_empties_the_queue(self, api):
        _add_run("r1")
        _add_run("r2", status="interrupted")
        _queue("r1", "a")
        _queue("r2", "b", minute=1)
        assert api.get("/runs/clear_all_runs", params={"confirm": "true"}).status_code == 200
        assert _queued_runs() == []

    def test_status_does_not_count_parts_without_a_run(self, api):
        from storage.metadata_db.db import execute
        _add_run("gone")
        _add_run("r1")
        _queue("gone", "a")
        _queue("r1", "b", minute=1)
        execute("DELETE FROM indexing_runs WHERE id = 'gone'")  # as runs were deleted before RUNS-005
        body = _backlog(api)
        assert (body["waiting"], body["paused"]) == (1, 0)


def test_migration_015_removes_parts_without_a_run(db):
    import sqlite3
    from storage.metadata_db.migrations import run_migrations
    _add_run("r1")
    _queue("r1", "kept")
    _queue("r1", "orphan", minute=1)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE document_parts_queue SET run_id = 'deleted' WHERE document_part_id = 'orphan'")
    conn.execute("DELETE FROM schema_migrations WHERE version = '015_queue_orphans'")
    conn.commit()
    run_migrations(conn)
    conn.commit()
    rows = conn.execute("SELECT document_part_id FROM document_parts_queue").fetchall()
    conn.close()
    assert rows == [("kept",)]
