"""The server does not embed documents (NO-TICKET.cpu-query-server M2,
RUNS-003, RUNS-002, QUEUE-001).

Through the real app (`api` fixture of test_embedding_leases.py). FastAPI's
test client runs background tasks before it returns, so a route that still
started an indexing loop would have embedded the parts by the time the
assertions run.
"""
import pytest

from test_queue_skip import _add, _discovered
from test_embedding_leases import CLAIM, _indexed_count, _rows, _status, api, db  # noqa: F401


def _new_run(api):
    return api.post("/runs/create", json={
        "source_type": "filesystem",
        "scope_json": {"type": "filesystem", "directories": ["/data"]},
    }).json()["run_id"]


def _claimed(api):
    return [p["document_part_id"] for p in api.post("/embedding/claim", json=CLAIM).json()["parts"]]


class TestRunsWaitForWorkers:

    def test_started_run_waits_with_its_parts_pending(self, api):
        run_id = _new_run(api)
        assert api.post(f"/runs/start_indexing/{run_id}").json()["status"] == "starting"
        assert _add(api, run_id, "p1", "c1") == "success"
        assert _add(api, run_id, "p2", "c2") == "success"
        api.post(f"/runs/discovering_stopped/{run_id}")

        assert _status(run_id) == "running"
        assert {k: v["state"] for k, v in _rows().items()} == {"p1": "pending", "p2": "pending"}
        assert api.store._data == []
        assert (_discovered(run_id), _indexed_count(run_id)) == (2, 0)

    def test_resumed_run_waits_too(self, api):
        run_id = _new_run(api)
        api.post(f"/runs/start_indexing/{run_id}")
        _add(api, run_id, "p1", "c1")
        api.post(f"/runs/request_stop/{run_id}")
        assert api.post(f"/runs/resume/{run_id}").json()["status"] == "resuming"
        assert _status(run_id) == "running"
        assert _rows()["p1"]["state"] == "pending"
        assert api.store._data == []


class TestStopRequests:

    @pytest.mark.parametrize("stop", ["request_stop", "stop_latest"])
    def test_stop_interrupts_at_once_and_resume_hands_parts_out(self, api, stop):
        run_id = _new_run(api)
        api.post(f"/runs/start_indexing/{run_id}")
        _add(api, run_id, "p1", "c1")
        target = run_id if stop == "request_stop" else "filesystem"
        assert api.post(f"/runs/{stop}/{target}").json()["status"] == "stop_requested"

        assert _status(run_id) == "interrupted"
        assert _claimed(api) == []

        api.post(f"/runs/resume/{run_id}")
        assert _claimed(api) == ["p1"]

    def test_stop_keeps_a_completed_run_completed(self, api):
        run_id = _new_run(api)
        api.post(f"/runs/start_indexing/{run_id}")
        api.post(f"/runs/discovering_stopped/{run_id}")
        assert _status(run_id) == "completed"
        api.post(f"/runs/request_stop/{run_id}")
        assert _status(run_id) == "completed"
