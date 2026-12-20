"""Skip check at queuing (NO-TICKET.cpu-query-server M1, QUEUE-004).

Unchanged parts of a non-forced run are completed when they are queued, by
POST /queue/add and by the server's Paperless scans, and again at a claim
for parts indexed since they were queued. Uses the real app through the
`api` fixture of test_embedding_leases.py.
"""
from unittest.mock import patch

from loseme_core.models import DocumentPart
from test_embedding_leases import CLAIM, T0, _add_run, _index_part, _indexed_count, _rows, _status, api, db  # noqa: F401


def _part(part_id, checksum):
    return DocumentPart(
        document_part_id=part_id, checksum=checksum, source_type="filesystem", device_id="dev",
        source_path=f"/data/{part_id}.txt", source_instance_id="src",
        unit_locator=f"filesystem:/data/{part_id}.txt", content_type="text/plain",
        extractor_name="plaintext", extractor_version="1.0", metadata_json={},
        created_at=T0, updated_at=T0, text="text of " + part_id, scope_json={"type": "filesystem"},
    )


def _add(api, run_id, part_id, checksum):
    body = {"run_id": run_id, "part": _part(part_id, checksum).model_dump(mode="json")}
    resp = api.post("/queue/add", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()["status"]


def _discovered(run_id):
    from storage.metadata_db.indexing_runs import load_run_by_id
    return load_run_by_id(run_id).discovered_document_count


def _force(run_id):
    from storage.metadata_db.indexing_runs import set_force_reprocess
    set_force_reprocess(run_id, True)


class TestQueueAdd:

    def test_unchanged_part_does_not_enter_the_queue(self, api):
        from storage.metadata_db.document_parts import get_document_part_by_id
        _add_run("r1")
        _index_part("p1", "c1")
        assert _add(api, "r1", "p1", "c1") == "skipped"
        assert _rows() == {}
        assert (_discovered("r1"), _indexed_count("r1")) == (1, 1)
        # Seen in this run, so the run's cleanup keeps its chunks.
        assert get_document_part_by_id("p1")["last_indexed_run_id"] == "r1"

    def test_changed_part_enters_the_queue(self, api):
        _add_run("r1")
        _index_part("p1", "old")
        assert _add(api, "r1", "p1", "new") == "success"
        assert _rows()["p1"]["state"] == "pending"
        assert (_discovered("r1"), _indexed_count("r1")) == (1, 0)

    def test_new_part_enters_the_queue(self, api):
        _add_run("r1")
        assert _add(api, "r1", "p1", "c1") == "success"
        assert "p1" in _rows()

    def test_forced_run_queues_an_unchanged_part_and_a_claim_hands_it_out(self, api):
        _add_run("r1")
        _force("r1")
        _index_part("p1", "c1")
        assert _add(api, "r1", "p1", "c1") == "success"
        parts = api.post("/embedding/claim", json=CLAIM).json()["parts"]
        assert [p["document_part_id"] for p in parts] == ["p1"]
        assert _indexed_count("r1") == 0

    def test_a_part_skipped_twice_in_one_run_counts_once(self, api):
        _add_run("r1")
        _index_part("p1", "c1")
        assert _add(api, "r1", "p1", "c1") == "skipped"
        assert _add(api, "r1", "p1", "c1") == "already_in_queue"
        assert (_discovered("r1"), _indexed_count("r1")) == (1, 1)

    def test_rescan_of_unchanged_source_completes_when_discovery_stops(self, api):
        _add_run("r1")
        _index_part("p1", "c1")
        _index_part("p2", "c2")
        assert _add(api, "r1", "p1", "c1") == "skipped"
        assert _add(api, "r1", "p2", "c2") == "skipped"
        api.post("/runs/discovering_stopped/r1")
        assert _status("r1") == "completed"


class TestClaimTimeSkip:

    def test_part_indexed_after_queuing_is_skipped_at_the_claim(self, api):
        _add_run("r1")
        assert _add(api, "r1", "p1", "c1") == "success"      # not indexed yet: queued
        _index_part("p1", "c1")                                # e.g. indexed by another run
        assert api.post("/embedding/claim", json=CLAIM).json()["parts"] == []
        assert "p1" not in _rows()
        assert _indexed_count("r1") == 1


class _FakeDocument:
    def __init__(self, parts):
        self.parts = parts


class TestPaperlessScan:

    def _scan(self, documents):
        from api.app.routes import paperless
        fake_source = type("FakeSource", (), {"iter_documents": lambda self: documents})()
        with patch("paperless_ingestion.PaperlessIngestionSource", return_value=fake_source):
            paperless.paperless_discovery_task(run_id="r1", source_id="s1", scope=object())

    def test_unchanged_parts_are_skipped_and_changed_ones_queued(self, api):
        _add_run("r1")
        _index_part("p1", "c1")
        self._scan([_FakeDocument([_part("p1", "c1"), _part("p2", "c2")])])
        assert list(_rows()) == ["p2"]
        assert (_discovered("r1"), _indexed_count("r1")) == (2, 1)
        assert _status("r1") == "running"     # p2 waits for a worker

    def test_scan_with_only_unchanged_parts_completes_the_run(self, api):
        _add_run("r1")
        _index_part("p1", "c1")
        self._scan([_FakeDocument([_part("p1", "c1")])])
        assert _rows() == {}
        assert _status("r1") == "completed"
