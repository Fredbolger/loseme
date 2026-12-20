"""Embedding worker (NO-TICKET.gpu-embedding-worker, M2).

WORKER-001 and WORKER-002 run the worker against the real app through
FastAPI's test client (the `api` fixture of test_embedding_leases.py: real
SQLite file, in-memory vector store of dimension 8, server identity "bge-m3"
with chunker "simple" 1.0). WORKER-003 uses httpx's mock transport.
"""
import json
import logging
from unittest.mock import patch

import httpx
import numpy as np
import pytest

from loseme_core.domain import EmbeddingOutput
from pipeline.chunking.simple_chunker import SimpleTextChunker
from pipeline.embeddings.dummy import DummyEmbeddingProvider
from test_embedding_leases import SERVER, T0, _add_run, _indexed_count, _rows, _status, api, db  # noqa: F401
from worker.client import EmbeddingClient
from worker.config import WorkerConfig
from worker.loop import MAX_RETRY_SECONDS, REFUSED_WAIT_SECONDS, Worker

LONG_TEXT = " ".join(f"word{i}" for i in range(500))  # about 3,900 characters: several chunks


class StopWorker(BaseException):
    """Ends Worker.run() from a patched sleep or submit, like a stopped container."""


def _queue(run_id, part_id, minute=0, text=LONG_TEXT):
    from datetime import timedelta
    from storage.metadata_db.document_parts_queue import add_document_part_to_queue
    created = (T0 + timedelta(minutes=minute)).isoformat()
    add_document_part_to_queue({
        "document_part_id": part_id, "checksum": "c-" + part_id, "source_type": "filesystem",
        "source_instance_id": "src", "device_id": "dev", "source_path": f"/data/{part_id}.txt",
        "metadata_json": {"k": "v"}, "unit_locator": f"filesystem:/data/{part_id}.txt",
        "content_type": "text/plain", "extractor_name": "plaintext", "extractor_version": "1.0",
        "created_at": created, "updated_at": created, "text": text,
        "scope_json": {"type": "filesystem"},
    }, run_id)


def _worker(http, batch_size=16, embedder=None, sleep=None, identity=SERVER):
    config = WorkerConfig(api_url="http://testserver", batch_size=batch_size, poll_seconds=30)
    return Worker(EmbeddingClient(http, "", identity), SimpleTextChunker(),
                  embedder or DummyEmbeddingProvider(dimension=8), config,
                  sleep=sleep or (lambda s: None))


def _stop_on_poll(sleeps):
    """A sleep that records the wait and stops the worker at its first wait,
    whatever its length (the test then checks it was the 30 s poll)."""
    def sleep(seconds):
        sleeps.append(seconds)
        raise StopWorker()
    return sleep


def _stored(store):
    return {c.id: (c, v) for c, v in store._data}


# --- WORKER-001: draining the queue against the real app ---------------------

class TestDrainsTheQueue:

    def test_drains_a_run_in_batches_and_completes_it(self, api):
        _add_run("r1", is_discovering=0)
        for i, part in enumerate(["p1", "p2", "p3"]):
            _queue("r1", part, minute=i)
        sleeps = []
        worker = _worker(api, batch_size=2, sleep=_stop_on_poll(sleeps))
        claims = []
        original_claim = worker.client.claim
        worker.client.claim = lambda limit, lease: claims.append(limit) or original_claim(limit, lease)

        with pytest.raises(StopWorker):
            worker.run()

        assert claims == [2, 2, 2]          # p1+p2, p3, then an empty claim
        assert sleeps == [30]               # waits only once the queue is empty
        assert _rows() == {}
        assert _indexed_count("r1") == 3
        assert _status("r1") == "completed"
        stored_parts = {c.document_part_id for c, _ in api.store._data}
        assert stored_parts == {"p1", "p2", "p3"}

    def test_each_part_is_submitted_before_the_next_is_chunked(self, api):
        _add_run("r1")
        _queue("r1", "p1", minute=0)
        _queue("r1", "p2", minute=1)
        worker = _worker(api, batch_size=2)
        events = []
        original_chunk = worker.chunker.chunk
        original_submit = worker.client.submit

        def chunk(part):
            events.append(("chunk", part.document_part_id))
            return original_chunk(part)

        def submit(part_id, token, chunks):
            events.append(("submit", part_id))
            result = original_submit(part_id, token, chunks)
            raise StopWorker()  # the container is stopped right after the first result

        worker.chunker.chunk = chunk
        worker.client.submit = submit
        with pytest.raises(StopWorker):
            worker.run_once()

        assert events == [("chunk", "p1"), ("submit", "p1")]
        rows = _rows()
        assert "p1" not in rows                      # stored and dequeued
        assert rows["p2"]["state"] == "leased"       # returns when its lease expires
        assert {c.document_part_id for c, _ in api.store._data} == {"p1"}


# --- WORKER-002: same results as in-process ingestion ------------------------

class TestSameResultsAsIngestion:

    def test_worker_and_in_process_ingestion_store_the_same_chunks(self, api):
        from api.app.routes import ingest
        from storage.vector_db.in_memory import InMemoryVectorStore
        _add_run("r1")
        _queue("r1", "p1")
        _worker(api).run_once()
        by_worker = _stored(api.store)
        assert len(by_worker) > 1  # several chunks, so IDs and indexes are compared

        # The same part ingested in-process, with the same chunker and model.
        queued = _claimable_copy()
        reference = InMemoryVectorStore(dimension=8)
        with patch.object(ingest, "store", reference), \
             patch.object(ingest, "chunker", SimpleTextChunker()), \
             patch.object(ingest, "embedding_provider", DummyEmbeddingProvider(dimension=8)):
            result = ingest.ingest_document_part(ingest.IngestDocumentPartRequest(**queued),
                                                 force_reprocess=True)
        assert result == {"accepted": True, "skipped": False}
        by_ingestion = _stored(reference)

        assert by_worker.keys() == by_ingestion.keys()
        for chunk_id, (chunk, vector) in by_worker.items():
            ref_chunk, ref_vector = by_ingestion[chunk_id]
            assert (chunk.text, chunk.index, chunk.unit_locator, chunk.metadata) == \
                   (ref_chunk.text, ref_chunk.index, ref_chunk.unit_locator, ref_chunk.metadata)
            assert (chunk.source_path, chunk.device_id, chunk.source_type) == \
                   (ref_chunk.source_path, ref_chunk.device_id, ref_chunk.source_type)
            assert vector == pytest.approx(ref_vector)

    def test_only_the_vectors_the_claim_names_are_sent(self):
        class FullEmbedder:
            def embed_document(self, text):
                return EmbeddingOutput(dense=np.ones(8, dtype=np.float32),
                                       sparse={17: np.float32(0.4), "23": 0.1},
                                       colbert_vec=np.ones((3, 8), dtype=np.float32))

        worker = _worker(httpx.Client(), embedder=FullEmbedder())
        part = _part_dict("p1", "some text")

        without_colbert = worker.embed_part(part, {"dense": 8, "sparse": True, "colbert": False})
        assert [c["colbert"] for c in without_colbert] == [None]
        assert without_colbert[0]["sparse"] == {"17": pytest.approx(0.4), "23": pytest.approx(0.1)}
        json.dumps(without_colbert)  # plain JSON values, no numpy types

        dense_only = worker.embed_part(part, {"dense": 8, "sparse": False, "colbert": False})
        assert dense_only[0]["sparse"] is None and dense_only[0]["colbert"] is None

        with_colbert = worker.embed_part(part, {"dense": 8, "sparse": True, "colbert": True})
        assert with_colbert[0]["colbert"] == [[1.0] * 8] * 3
        json.dumps(with_colbert)


def _part_dict(part_id, text):
    return {
        "document_part_id": part_id, "lease_token": "t-" + part_id, "run_id": "r1", "text": text,
        "checksum": "c-" + part_id, "source_type": "filesystem", "source_instance_id": "src",
        "device_id": "dev", "source_path": f"/data/{part_id}.txt", "unit_locator": "loc",
        "content_type": "text/plain", "extractor_name": "plaintext", "extractor_version": "1.0",
        "metadata_json": {}, "scope_json": {"type": "filesystem"},
        "created_at": T0.isoformat(), "updated_at": T0.isoformat(),
    }


def _claimable_copy():
    """The fields of part p1 as the ingest route receives them."""
    part = _part_dict("p1", LONG_TEXT)
    part.update(unit_locator="filesystem:/data/p1.txt", metadata_json={"k": "v"})
    return {k: v for k, v in part.items() if k != "lease_token"}


# --- WORKER-003: unavailable or refusing server, failing parts ---------------

def _mock_server(handler):
    return httpx.Client(base_url="http://server", transport=httpx.MockTransport(handler))


def _run_until(worker_sleeps, max_sleeps):
    def sleep(seconds):
        worker_sleeps.append(seconds)
        if len(worker_sleeps) >= max_sleeps:
            raise StopWorker()
    return sleep


class TestUnavailableOrRefusingServer:

    @pytest.mark.parametrize("failure", ["unreachable", "server error"])
    def test_waits_grow_up_to_five_minutes_without_exiting(self, failure):
        def handler(request):
            if failure == "unreachable":
                raise httpx.ConnectError("connection refused", request=request)
            return httpx.Response(500, text="boom")

        sleeps = []
        worker = _worker(_mock_server(handler), sleep=_run_until(sleeps, 9))
        with pytest.raises(StopWorker):
            worker.run()
        assert sleeps == [5, 10, 20, 40, 80, 160, 300, 300, 300]
        assert MAX_RETRY_SECONDS == 300

    def test_waits_start_over_after_a_successful_claim(self):
        answers = iter([500, 500, 200, 500])

        def handler(request):
            status = next(answers)
            return httpx.Response(status, json={"parts": [], "vectors": {}} if status == 200 else None)

        sleeps = []
        worker = _worker(_mock_server(handler), sleep=_run_until(sleeps, 4))
        with pytest.raises(StopWorker):
            worker.run()
        assert sleeps == [5, 10, 30, 5]

    def test_refused_identity_is_logged_and_waits_five_minutes(self, caplog):
        requests = []

        def handler(request):
            requests.append(request.url.path)
            return httpx.Response(409, json={"detail": "differs", "server": {
                "model": "bge-m3", "chunker": {"name": "semantic", "version": "1.0"}}})

        sleeps = []
        worker = _worker(_mock_server(handler), sleep=_run_until(sleeps, 2))
        with caplog.at_level(logging.ERROR), pytest.raises(StopWorker):
            worker.run()
        assert sleeps == [REFUSED_WAIT_SECONDS, REFUSED_WAIT_SECONDS] and REFUSED_WAIT_SECONDS == 300
        assert requests == ["/embedding/claim", "/embedding/claim"]  # one claim per wait
        message = caplog.text
        assert "'name': 'simple'" in message and "'name': 'semantic'" in message

    def test_failing_part_is_skipped_and_refusals_are_logged(self, caplog):
        submitted = []

        def handler(request):
            body = json.loads(request.content)
            if request.url.path == "/embedding/claim":
                return httpx.Response(200, json={
                    "parts": [_part_dict("p1", "poison"), _part_dict("p2", "fine")],
                    "vectors": {"dense": 8, "sparse": False, "colbert": False}})
            (part,) = body["parts"]
            submitted.append(part["document_part_id"])
            return httpx.Response(200, json={"accepted": [], "refused": [
                {"document_part_id": part["document_part_id"], "reason": "stale lease token"}]})

        class PoisonEmbedder(DummyEmbeddingProvider):
            def embed_document(self, text):
                if text == "poison":
                    raise RuntimeError("CUDA out of memory")
                return super().embed_document(text)

        worker = _worker(_mock_server(handler), embedder=PoisonEmbedder(dimension=8))
        with caplog.at_level(logging.WARNING):
            assert worker.run_once() == 2
        assert submitted == ["p2"]
        assert "p1" in caplog.text and "CUDA out of memory" in caplog.text
        assert "Server refused part p2: stale lease token" in caplog.text


# --- WORKER-004: configuration from the environment --------------------------

class TestConfiguration:

    def test_defaults(self):
        assert WorkerConfig.from_env({}) == WorkerConfig(
            api_url="http://localhost:8000", api_key="", batch_size=16, lease_seconds=600, poll_seconds=30.0)

    def test_values_from_the_environment(self):
        config = WorkerConfig.from_env({
            "LOSEME_API_URL": "http://ryzen:8000/", "LOSEME_API_KEY": " k ",
            "LOSEME_WORKER_BATCH_SIZE": "32", "LOSEME_WORKER_LEASE_SECONDS": "900",
            "LOSEME_WORKER_POLL_SECONDS": "5",
        })
        assert config == WorkerConfig(api_url="http://ryzen:8000", api_key="k", batch_size=32,
                                      lease_seconds=900, poll_seconds=5.0)

    def test_the_api_key_is_sent(self):
        seen = []

        def handler(request):
            seen.append(request.headers.get("X-API-Key"))
            return httpx.Response(200, json={"parts": [], "vectors": {}})

        EmbeddingClient(_mock_server(handler), "secret-for-test", SERVER).claim(1, 60)
        assert seen == ["secret-for-test"]
