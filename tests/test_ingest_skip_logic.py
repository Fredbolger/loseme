"""
test_ingest_skip_logic.py — Skip / reprocess logic of ingestion.

Documents unchanged since they were last indexed must be skipped. Any change
to checksum, extractor name or extractor version must trigger reprocessing;
a forced run reprocesses everything.

Since NO-TICKET.cpu-query-server the server no longer ingests parts itself
(RUNS-003): a scan queues parts through POST /queue/add, where unchanged
parts are skipped (QUEUE-004), and an embedding worker indexes the rest.
These tests run that flow end to end against the real app: the worker from
server/worker indexes a part, a later scan queues it again.
"""
from loseme_core.models import DocumentPart
from test_embedding_leases import T0, _indexed_count, _rows, api, db  # noqa: F401
from test_embedding_worker import _worker


def _part(part_id, text, extractor_name="plaintext", extractor_version="1.0", checksum=None):
    import hashlib
    return DocumentPart(
        document_part_id=part_id,
        checksum=checksum or hashlib.sha256(text.encode()).hexdigest(),
        source_type="filesystem", device_id="dev", source_path=f"/data/{part_id}.txt",
        source_instance_id="src", unit_locator=f"filesystem:/data/{part_id}.txt",
        content_type="text/plain", extractor_name=extractor_name,
        extractor_version=extractor_version, metadata_json={},
        created_at=T0, updated_at=T0, text=text, scope_json={"type": "filesystem"},
    )


def _scan(api, run_id, part, force=False):
    """A one-part scan as the CLI runs it: create and start a run, queue the
    part, stop discovery. Returns the status of POST /queue/add."""
    created = api.post("/runs/create", json={
        "source_type": "filesystem",
        "scope_json": {"type": "filesystem", "directories": ["/data"]},
    }).json()["run_id"]
    api.post(f"/runs/start_indexing/{created}", params={"force_reprocess": force})
    resp = api.post("/queue/add", json={"run_id": created, "part": part.model_dump(mode="json")})
    assert resp.status_code == 200, resp.text
    api.post(f"/runs/discovering_stopped/{created}")
    run_id.append(created)
    return resp.json()["status"]


def _index(api, part):
    """Scan the part and let the worker embed it."""
    runs = []
    assert _scan(api, runs, part) == "success"
    assert _worker(api).run_once() == 1
    return runs[-1]


def _status(api, run_id):
    return {r["run_id"]: r for r in api.get("/runs/list").json()["runs"]}[run_id]["status"]


# ===========================================================================
# Skip unchanged documents
# ===========================================================================

class TestSkipUnchangedDocument:

    def test_first_scan_queues_the_part(self, api):
        runs = []
        assert _scan(api, runs, _part("p1", "hello")) == "success"
        assert "p1" in _rows()

    def test_second_scan_of_the_same_document_is_skipped(self, api):
        _index(api, _part("p1", "same content"))
        runs = []
        assert _scan(api, runs, _part("p1", "same content")) == "skipped"
        assert _rows() == {}

    def test_skipped_document_counts_as_indexed_and_completes_the_run(self, api):
        _index(api, _part("p1", "stable text"))
        runs = []
        _scan(api, runs, _part("p1", "stable text"))
        assert _indexed_count(runs[0]) == 1
        assert _status(api, runs[0]) == "completed"


# ===========================================================================
# Reprocess on change
# ===========================================================================

class TestReprocessOnChange:

    def test_changed_checksum_triggers_reprocess(self, api):
        _index(api, _part("p1", "original text"))
        runs = []
        assert _scan(api, runs, _part("p1", "modified text")) == "success"
        assert "p1" in _rows()

    def test_changed_extractor_version_triggers_reprocess(self, api):
        _index(api, _part("p1", "text", extractor_version="0.1"))
        runs = []
        assert _scan(api, runs, _part("p1", "text", extractor_version="0.2")) == "success"

    def test_changed_extractor_name_triggers_reprocess(self, api):
        _index(api, _part("p1", "text", extractor_name="plaintext"))
        runs = []
        assert _scan(api, runs, _part("p1", "text", extractor_name="other_extractor")) == "success"

    def test_force_reprocess_ignores_skip(self, api):
        _index(api, _part("p1", "text"))
        runs = []
        assert _scan(api, runs, _part("p1", "text"), force=True) == "success"
        assert _worker(api).run_once() == 1     # handed out and embedded again
        assert _status(api, runs[0]) == "completed"


# ===========================================================================
# Counters
# ===========================================================================

class TestIngestCounters:

    def test_indexing_increments_indexed_count(self, api):
        run_id = _index(api, _part("p1", "count me"))
        assert _indexed_count(run_id) == 1
        assert _status(api, run_id) == "completed"
