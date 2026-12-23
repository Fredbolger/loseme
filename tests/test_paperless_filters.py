"""
Document selection of a Paperless source (develop/specs/paperless.md).

PAPERLESS-001: a scope without selections discovers nothing.
PAPERLESS-002: tag, correspondent and document type selections combine with OR.

The fake client behaves like Paperless-ngx: filter parameters sent in one
request are combined with AND.
"""

import pytest

import paperless_ingestion
from loseme_core.paperless_model import PaperlessIndexingScope

TRAVEL, TAX = 1, 2            # tag ids
INVOICE, LETTER = 10, 11      # document type ids
BANK = 20                     # correspondent id

DOCS = [
    {"id": 1, "title": "A", "tags": [TRAVEL], "correspondent": None, "document_type": LETTER},
    {"id": 2, "title": "B", "tags": [], "correspondent": None, "document_type": INVOICE},
    {"id": 3, "title": "C", "tags": [TRAVEL], "correspondent": None, "document_type": INVOICE},
    {"id": 4, "title": "D", "tags": [], "correspondent": None, "document_type": LETTER},
    {"id": 5, "title": "E", "tags": [TAX], "correspondent": BANK, "document_type": LETTER},
]


class FakePaperlessClient:
    def __init__(self, *args, **kwargs):
        self.calls = []

    def list_all_documents(self, tag_ids=None, correspondent_ids=None, document_type_ids=None):
        self.calls.append(
            {"tag_ids": tag_ids, "correspondent_ids": correspondent_ids, "document_type_ids": document_type_ids}
        )

        def matches(doc):
            if tag_ids and not set(doc["tags"]) & set(tag_ids):
                return False
            if correspondent_ids and doc["correspondent"] not in correspondent_ids:
                return False
            if document_type_ids and doc["document_type"] not in document_type_ids:
                return False
            return True

        return [dict(d) for d in DOCS if matches(d)]


class FakeConnection:
    base_url = "http://paperless.invalid"
    api_token = "x"


@pytest.fixture
def make_source(monkeypatch):
    monkeypatch.setattr(paperless_ingestion, "get_paperless_connection", lambda _id: FakeConnection())
    monkeypatch.setattr(paperless_ingestion, "PaperlessApiClient", FakePaperlessClient)

    def _make(**filters):
        scope = PaperlessIndexingScope(connection_id="conn", **filters)
        return paperless_ingestion.PaperlessIngestionSource(scope=scope, should_stop=lambda: False)

    return _make


def discovered_ids(source):
    return [d["id"] for d in source._get_documents_to_ingest()]


def test_paperless_002_tag_or_document_type(make_source):
    source = make_source(tag_ids=[TRAVEL], document_type_ids=[INVOICE])

    ids = discovered_ids(source)

    assert sorted(ids) == [1, 2, 3]
    assert len(ids) == len(set(ids)), "a document matching several selections is discovered once"


def test_paperless_002_no_request_combines_filter_kinds(make_source):
    source = make_source(tag_ids=[TRAVEL], correspondent_ids=[BANK], document_type_ids=[INVOICE])

    source._get_documents_to_ingest()

    for call in source.api_client.calls:
        kinds = [k for k, v in call.items() if v]
        assert len(kinds) == 1, f"request combines filter kinds: {call}"


def test_paperless_002_all_three_kinds(make_source):
    source = make_source(tag_ids=[TRAVEL], correspondent_ids=[BANK], document_type_ids=[INVOICE])

    assert sorted(discovered_ids(source)) == [1, 2, 3, 5]


def test_paperless_002_several_tags(make_source):
    source = make_source(tag_ids=[TRAVEL, TAX])

    assert sorted(discovered_ids(source)) == [1, 3, 5]


def test_paperless_001_empty_scope_discovers_nothing(make_source):
    source = make_source()

    assert discovered_ids(source) == []
    assert source.api_client.calls == []
