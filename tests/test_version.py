"""Version stamp and protocol (NO-TICKET.version-stamp, M1 and M2).

VER-001: GET /version reports version, commit and protocol without an API
key; the worker logs its own at start. VER-002: claims and results with
another or no protocol are refused with 409; the worker logs both sides and
waits. Through the real app (`api` fixture of test_embedding_leases) and the
worker against it.
"""
import json
import logging
import re
from unittest.mock import patch

import httpx
import pytest

from loseme_core import version as version_module
from loseme_core.version import PROTOCOL, build_info
from test_embedding_leases import CLAIM, SERVER, _add_run, _claim_one, _queue, _rows, _stored_ids, api, db  # noqa: F401
from test_embedding_worker import StopWorker, _mock_server, _run_until, _worker
from worker.client import EmbeddingClient
from worker.loop import REFUSED_WAIT_SECONDS

REPO_VERSION = (version_module.Path(version_module.__file__).resolve().parents[2] / "VERSION").read_text().strip()


# --- VER-001: build info -----------------------------------------------------

class TestBuildInfo:

    def test_version_from_the_repository_and_commit_from_the_environment(self, monkeypatch):
        monkeypatch.delenv("LOSEME_VERSION_FILE", raising=False)
        monkeypatch.setenv("LOSEME_COMMIT", "4d56f41")
        assert build_info() == {"version": REPO_VERSION, "commit": "4d56f41", "protocol": PROTOCOL}

    def test_commit_unknown_without_the_build_argument(self, monkeypatch):
        monkeypatch.delenv("LOSEME_COMMIT", raising=False)
        assert build_info()["commit"] == "unknown"
        monkeypatch.setenv("LOSEME_COMMIT", "")
        assert build_info()["commit"] == "unknown"

    def test_version_file_from_the_environment(self, monkeypatch, tmp_path):
        (tmp_path / "VERSION").write_text("0.12\n")
        monkeypatch.setenv("LOSEME_VERSION_FILE", str(tmp_path / "VERSION"))
        assert build_info()["version"] == "0.12"


class TestVersionRoute:

    def test_reports_version_commit_and_protocol_without_a_key(self, api, monkeypatch):
        monkeypatch.setenv("LOSEME_COMMIT", "4d56f41")
        with patch("api.app.core.auth._API_KEY", "secret-for-test"):
            resp = api.get("/version")
        assert resp.status_code == 200
        assert resp.json() == {"version": REPO_VERSION, "commit": "4d56f41", "protocol": PROTOCOL}

    def test_commit_unknown_when_built_without_it(self, api, monkeypatch):
        monkeypatch.delenv("LOSEME_COMMIT", raising=False)
        assert api.get("/version").json()["commit"] == "unknown"


# --- VER-002: protocol check on the server -----------------------------------

def _server_part():
    return {**SERVER, **build_info()}


class TestProtocolRefused:

    @pytest.mark.parametrize("protocol", [PROTOCOL + 1, None])
    def test_claim_with_other_or_no_protocol_is_409_and_leases_nothing(self, api, protocol):
        _add_run("r1")
        _queue("r1", "p1")
        body = {k: v for k, v in CLAIM.items() if k != "protocol"}
        if protocol is not None:
            body["protocol"] = protocol
        resp = api.post("/embedding/claim", json=body)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Protocol differs from the server's"
        assert resp.json()["server"] == _server_part()
        assert _rows()["p1"]["state"] == "pending"

    def test_result_with_other_protocol_is_409_and_stores_nothing(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        token = _claim_one(api)
        chunk = {"id": "C1", "text": "t", "index": 0, "unit_locator": "loc", "metadata": {},
                 "dense": [0.1] * 8, "sparse": None, "colbert": None}
        resp = api.post("/embedding/results", json={**CLAIM, "protocol": PROTOCOL + 1, "parts": [
            {"document_part_id": "p1", "lease_token": token, "chunks": [chunk]}]})
        assert resp.status_code == 409
        assert resp.json()["server"]["protocol"] == PROTOCOL
        assert _stored_ids(api) == []
        assert _rows()["p1"]["state"] == "leased"

    def test_matching_protocol_is_served(self, api):
        _add_run("r1")
        _queue("r1", "p1")
        assert api.post("/embedding/claim", json=CLAIM).status_code == 200


# --- VER-001, VER-002: the worker --------------------------------------------

class TestWorker:

    def test_sends_its_protocol_with_claims_and_results(self):
        bodies = []

        def handler(request):
            bodies.append((request.url.path, json.loads(request.content)))
            return httpx.Response(200, json={"parts": [], "vectors": {}, "accepted": [], "refused": []})

        client = EmbeddingClient(_mock_server(handler), "", SERVER)
        client.claim(1, 60)
        client.submit("p1", "tok", [])
        assert [(path, body["protocol"]) for path, body in bodies] == \
            [("/embedding/claim", PROTOCOL), ("/embedding/results", PROTOCOL)]

    def test_logs_its_version_commit_and_protocol_at_start(self, caplog, monkeypatch):
        monkeypatch.setenv("LOSEME_COMMIT", "4d56f41")

        def handler(request):
            return httpx.Response(200, json={"parts": [], "vectors": {}})

        sleeps = []
        worker = _worker(_mock_server(handler), sleep=_run_until(sleeps, 1))
        with caplog.at_level(logging.INFO), pytest.raises(StopWorker):
            worker.run()
        assert f"Worker {REPO_VERSION} (4d56f41), protocol {PROTOCOL} started" in caplog.text

    def test_protocol_refusal_logs_both_sides_and_waits_five_minutes(self, api, caplog, monkeypatch):
        """Against the real app: a worker of another protocol is refused."""
        monkeypatch.setenv("LOSEME_COMMIT", "9b6f55d")
        _add_run("r1")
        _queue("r1", "p1")
        sleeps = []
        worker = _worker(api, sleep=_run_until(sleeps, 1))
        worker.client = EmbeddingClient(api, "", SERVER, protocol=PROTOCOL + 1)
        with caplog.at_level(logging.ERROR), pytest.raises(StopWorker):
            worker.run()
        assert sleeps == [REFUSED_WAIT_SECONDS] and REFUSED_WAIT_SECONDS == 300
        message = caplog.text
        assert "Protocol differs from the server's" in message
        assert f"protocol {PROTOCOL + 1}" in message and f"protocol {PROTOCOL}," in message
        assert f"server {REPO_VERSION} (9b6f55d)" in message
        assert _rows()["p1"]["state"] == "pending"


# --- VER-002: the web client speaks the same protocol ------------------------

WEB_VERSION_TS = version_module.Path(version_module.__file__).resolve().parents[2] / "client/npm/web-next/lib/version.ts"


def test_web_client_protocol_equals_the_servers():
    match = re.search(r"^export const WEB_PROTOCOL = (\d+);$", WEB_VERSION_TS.read_text(), re.MULTILINE)
    assert match, f"WEB_PROTOCOL not found in {WEB_VERSION_TS}"
    assert int(match.group(1)) == PROTOCOL, (
        f"WEB_PROTOCOL in lib/version.ts is {match.group(1)}, PROTOCOL in loseme_core is {PROTOCOL}; bump both"
    )
