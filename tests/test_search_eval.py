"""
test_search_eval.py — search evaluation set (change NO-TICKET.search-eval-set).

M1: eval set loading/validation, matching, metrics, latency stats and report
comparison. Pure functions: no model, no vector store.
M2: the runner against the live search path, with InMemoryVectorStore and
DummyEmbeddingProvider (no Qdrant, no GPU).
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.eval_search import (
    EvalQuery,
    EvalSetError,
    aggregate_ranks,
    compare_reports,
    first_match_rank,
    format_comparison,
    latency_stats,
    load_eval_set,
    matches,
    parse_eval_set,
    per_language,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_SET = REPO_ROOT / "eval" / "search_eval.example.json"


def _entry(qid="q1", query="some query", expected=("a/b",), **extra):
    e = {"id": qid, "query": query, "expected": list(expected)}
    e.update(extra)
    return e


# ===========================================================================
# Loading and validation
# ===========================================================================

class TestParseEvalSet:

    def test_valid_set_is_parsed(self):
        queries = parse_eval_set({"queries": [_entry(lang="de"), _entry("q2", expected=("x", "y"))]})
        assert queries == [
            EvalQuery(id="q1", query="some query", expected=("a/b",), lang="de"),
            EvalQuery(id="q2", query="some query", expected=("x", "y"), lang=None),
        ]

    def test_duplicate_id_is_rejected_naming_the_entry(self):
        with pytest.raises(EvalSetError, match=r"entry 2 \(id 'dup'\): duplicate id"):
            parse_eval_set({"queries": [_entry("dup"), _entry("dup")]})

    def test_empty_expected_is_rejected_naming_the_entry(self):
        with pytest.raises(EvalSetError, match=r"entry 1 \(id 'q1'\).*expected"):
            parse_eval_set({"queries": [_entry(expected=())]})

    def test_blank_expected_fragment_is_rejected(self):
        with pytest.raises(EvalSetError, match=r"expected"):
            parse_eval_set({"queries": [_entry(expected=("ok", "  "))]})

    def test_missing_query_is_rejected_naming_the_entry(self):
        entry = _entry("no-query")
        del entry["query"]
        with pytest.raises(EvalSetError, match=r"entry 1 \(id 'no-query'\).*query"):
            parse_eval_set({"queries": [entry]})

    def test_missing_id_is_rejected_naming_the_position(self):
        entry = _entry()
        del entry["id"]
        with pytest.raises(EvalSetError, match=r"entry 1: missing or empty \"id\""):
            parse_eval_set({"queries": [entry]})

    def test_wrong_top_level_shape_is_rejected(self):
        with pytest.raises(EvalSetError, match="queries"):
            parse_eval_set([_entry()])

    def test_empty_set_is_rejected(self):
        with pytest.raises(EvalSetError, match="no queries"):
            parse_eval_set({"queries": []})

    def test_load_reports_invalid_json_with_path(self, tmp_path):
        f = tmp_path / "broken.json"
        f.write_text("{not json")
        with pytest.raises(EvalSetError, match="broken.json: invalid JSON"):
            load_eval_set(f)

    def test_load_prefixes_validation_errors_with_path(self, tmp_path):
        f = tmp_path / "set.json"
        f.write_text(json.dumps({"queries": [_entry("dup"), _entry("dup")]}))
        with pytest.raises(EvalSetError, match=r"set.json: entry 2"):
            load_eval_set(f)


# ===========================================================================
# Matching and metrics
# ===========================================================================

class TestMatching:

    def test_fragment_is_substring_of_source_path(self):
        assert matches("/home/u/Finanzamt/2024/Bescheid.pdf", ["Finanzamt/2024/Bescheid"])

    def test_any_of_several_fragments_matches(self):
        assert matches("/mail/Inbox::Message-ID:<abc@x>", ["nothing", "<abc@x>"])

    def test_no_match_and_missing_path(self):
        assert not matches("/home/u/other.txt", ["Bescheid"])
        assert not matches(None, ["Bescheid"])
        assert not matches("", ["Bescheid"])

    def test_first_match_rank_is_one_based(self):
        paths = ["/a/x", "/b/hit", "/c/hit"]
        assert first_match_rank(paths, ["hit"]) == 2

    def test_first_match_rank_respects_k(self):
        paths = [f"/doc/{i}" for i in range(12)] + ["/doc/hit"]
        assert first_match_rank(paths, ["hit"], k=10) is None


class TestAggregates:
    # Four fake queries: match at rank 1, match at rank 7, no match,
    # and a query whose second expected fragment matches at rank 3.

    @pytest.fixture
    def ranks(self):
        results = {
            "rank1": ["/x/hit-a", "/x/b"],
            "rank7": [f"/x/{i}" for i in range(6)] + ["/x/hit-b"],
            "none": [f"/x/{i}" for i in range(10)],
            "multi": ["/x/0", "/x/1", "/mail::<msg@id>"],
        }
        expected = {
            "rank1": ["hit-a"],
            "rank7": ["hit-b"],
            "none": ["never"],
            "multi": ["not-there", "<msg@id>"],
        }
        return [first_match_rank(results[q], expected[q]) for q in results]

    def test_ranks(self, ranks):
        assert ranks == [1, 7, None, 3]

    def test_hit_at_k(self, ranks):
        agg = aggregate_ranks(ranks)
        assert agg["hit@1"] == pytest.approx(1 / 4)
        assert agg["hit@5"] == pytest.approx(2 / 4)
        assert agg["hit@10"] == pytest.approx(3 / 4)

    def test_mrr_at_10(self, ranks):
        agg = aggregate_ranks(ranks)
        assert agg["mrr@10"] == pytest.approx((1 + 1 / 7 + 0 + 1 / 3) / 4)

    def test_rank_beyond_k_does_not_count(self):
        agg = aggregate_ranks([11, None])
        assert agg["hit@10"] == 0
        assert agg["mrr@10"] == 0

    def test_empty_ranks_raise(self):
        with pytest.raises(ValueError):
            aggregate_ranks([])

    def test_per_language_groups_by_lang(self):
        queries = [
            EvalQuery("a", "q", ("x",), "de"),
            EvalQuery("b", "q", ("x",), "de"),
            EvalQuery("c", "q", ("x",), "en"),
            EvalQuery("d", "q", ("x",), None),
        ]
        out = per_language(queries, [1, None, 2, 1])
        assert set(out) == {"de", "en"}
        assert out["de"]["hit@10"] == pytest.approx(0.5)
        assert out["en"]["mrr@10"] == pytest.approx(0.5)


class TestLatencyStats:

    def test_p50_p95_max_in_ms(self):
        timings = [0.1 * i for i in range(1, 21)]  # 0.1 s .. 2.0 s
        stats = latency_stats(timings)
        assert stats["latency_p50_ms"] == pytest.approx(1000)   # 10th of 20
        assert stats["latency_p95_ms"] == pytest.approx(1900)   # 19th of 20
        assert stats["latency_max_ms"] == pytest.approx(2000)

    def test_single_value(self):
        assert latency_stats([0.25]) == {
            "latency_p50_ms": pytest.approx(250),
            "latency_p95_ms": pytest.approx(250),
            "latency_max_ms": pytest.approx(250),
        }


# ===========================================================================
# Report comparison
# ===========================================================================

class TestCompareReports:

    @pytest.fixture
    def reports(self):
        old = {
            "aggregates": {"hit@10": 0.5, "mrr@10": 0.4, "latency_p50_ms": 800.0, "device": "cpu"},
            "queries": [
                {"id": "kept", "rank": 2},
                {"id": "lost", "rank": 4},
                {"id": "gained", "rank": None},
                {"id": "still-miss", "rank": 12},
                {"id": "removed", "rank": 1},
            ],
        }
        new = {
            "aggregates": {"hit@10": 0.75, "mrr@10": 0.35, "latency_p50_ms": 300.0, "device": "cpu"},
            "queries": [
                {"id": "kept", "rank": 1},
                {"id": "lost", "rank": None},
                {"id": "gained", "rank": 9},
                {"id": "still-miss", "rank": None},
                {"id": "added", "rank": 1},
            ],
        }
        return old, new

    def test_aggregate_differences(self, reports):
        cmp = compare_reports(*reports)
        assert cmp["aggregates"]["hit@10"] == {"old": 0.5, "new": 0.75, "diff": pytest.approx(0.25)}
        assert cmp["aggregates"]["latency_p50_ms"]["diff"] == pytest.approx(-500.0)
        assert "device" not in cmp["aggregates"]  # non-numeric values are skipped

    def test_gained_and_lost_hits_at_10(self, reports):
        cmp = compare_reports(*reports)
        assert cmp["gained"] == ["gained"]
        assert cmp["lost"] == ["lost"]

    def test_queries_present_in_one_report_only(self, reports):
        cmp = compare_reports(*reports)
        assert cmp["only_in_old"] == ["removed"]
        assert cmp["only_in_new"] == ["added"]

    def test_format_lists_gained_and_lost(self, reports):
        text = format_comparison(compare_reports(*reports))
        assert "hit@10" in text
        assert "gained a hit@10: gained" in text
        assert "lost a hit@10:   lost" in text


# ===========================================================================
# Example set and git-ignore
# ===========================================================================

class TestExampleSet:

    def test_example_set_loads(self):
        queries = load_eval_set(EXAMPLE_SET)
        assert len(queries) >= 2

    def test_example_set_uses_only_example_data(self):
        text = EXAMPLE_SET.read_text(encoding="utf-8")
        assert "example" in text
        for q in load_eval_set(EXAMPLE_SET):
            assert q.id.startswith("example-")

    @pytest.mark.skipif(shutil.which("git") is None, reason="git binary not available")
    def test_local_eval_set_is_git_ignored(self):
        result = subprocess.run(
            ["git", "check-ignore", "-q", "eval/search_eval.local.json"],
            cwd=REPO_ROOT,
        )
        assert result.returncode == 0, "eval/*.local.json must be git-ignored"


# ===========================================================================
# M2: runner against the live search path
# ===========================================================================

REPORT_FIELDS = {
    "timestamp", "git_commit", "embedding_model", "vector_storage", "point_count",
    "device", "k", "query_count", "aggregates", "per_language", "queries",
}
AGGREGATE_FIELDS = {
    "hit@1", "hit@5", "hit@10", "mrr@10",
    "latency_p50_ms", "latency_p95_ms", "latency_max_ms", "model_load_ms",
}


@pytest.fixture
def search_env(tmp_path):
    """In-memory store holding one chunk per example query, dummy embedder,
    temporary metadata DB with the search history schema."""
    from unittest.mock import patch
    from loseme_core.document_models import Chunk
    from pipeline.embeddings.dummy import DummyEmbeddingProvider
    from storage.vector_db.in_memory import InMemoryVectorStore

    store = InMemoryVectorStore(dimension=384)
    embedder = DummyEmbeddingProvider(dimension=384)
    for i, q in enumerate(load_eval_set(EXAMPLE_SET)):
        chunk = Chunk(
            id=f"chunk-{i}", source_type="filesystem",
            source_path=f"/data/{q.expected[0]}/file.pdf", text=q.query,
            document_part_id=f"part-{i}", device_id="test-device",
            unit_locator=f"filesystem:/data/{i}", index=0,
        )
        store.add(chunk, embedder.embed_document(q.query))

    db_path = tmp_path / "metadata.db"
    # Importing the search route imports the route package, whose ingest
    # module builds a chunker, embedder and store at import time: patch the
    # builders first (same approach as test_api_integration.py).
    with patch("storage.metadata_db.db.DB_PATH", db_path), \
         patch("wiring.build_embedding_provider", return_value=embedder), \
         patch("storage.vector_db.runtime.get_vector_store", return_value=store), \
         patch("storage.vector_db.runtime.get_embedding_provider", return_value=embedder), \
         patch("api.app.routes.search.get_vector_store", return_value=store):
        from storage.metadata_db.db import init_db
        from storage.metadata_db.search_sessions import init_search_history_schema
        init_db()
        init_search_history_schema()
        yield {"store": store, "db_path": db_path}


def _session_rows(db_path):
    import sqlite3
    conn = sqlite3.connect(db_path)
    try:
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                     for t in ("search_sessions", "session_messages"))
    finally:
        conn.close()


class TestRunner:

    def test_run_queries_times_each_query_after_warmup(self):
        from scripts.eval_search import run_queries
        queries = [EvalQuery("a", "qa", ("hit",)), EvalQuery("b", "qb", ("nope",))]
        calls = []

        def search(embedding, k):
            calls.append(embedding)
            return [{"source_path": "/x/hit"}, {"source_path": "/x/other"}]

        ticks = iter([0.0, 0.5, 1.0, 1.25])
        results, timings = run_queries(queries, embed=lambda q: q, search=search, k=10,
                                       clock=lambda: next(ticks))
        assert calls == ["qa", "qa", "qb"]          # one warm-up call first
        assert timings == [0.5, 0.25]
        assert [r["rank"] for r in results] == [1, None]
        assert results[0]["top_paths"] == ["/x/hit", "/x/other"]

    def test_evaluate_writes_full_report_on_example_set(self, search_env, tmp_path):
        from scripts.eval_search import main
        out = tmp_path / "report.json"
        assert main(["--set", str(EXAMPLE_SET), "--output", str(out)]) == 0
        report = json.loads(out.read_text())
        assert REPORT_FIELDS <= report.keys()
        assert AGGREGATE_FIELDS <= report["aggregates"].keys()
        assert report["query_count"] == 3
        assert report["point_count"] == 3
        assert report["k"] == 10
        # every example query has its expected chunk in a 3-chunk store
        assert report["aggregates"]["hit@10"] == pytest.approx(1.0)
        assert {q["id"] for q in report["queries"]} == {q.id for q in load_eval_set(EXAMPLE_SET)}
        assert set(report["per_language"]) == {"de", "en"}

    def test_compare_option_prints_comparison(self, search_env, tmp_path, capsys):
        from scripts.eval_search import main
        first, second = tmp_path / "a.json", tmp_path / "b.json"
        assert main(["--set", str(EXAMPLE_SET), "--output", str(first)]) == 0
        assert main(["--set", str(EXAMPLE_SET), "--output", str(second),
                     "--compare", str(first)]) == 0
        assert "gained a hit@10" in capsys.readouterr().out

    def test_run_creates_no_search_sessions(self, search_env, tmp_path):
        from scripts.eval_search import main
        before = _session_rows(search_env["db_path"])
        assert main(["--set", str(EXAMPLE_SET), "--output", str(tmp_path / "r.json")]) == 0
        assert _session_rows(search_env["db_path"]) == before

    def test_cpu_only_hides_gpus_and_records_cpu(self, search_env, tmp_path, monkeypatch):
        from scripts.eval_search import detect_device, main
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")   # restored after the test
        monkeypatch.setenv("LOSEME_USE_CUDA", "true")
        out = tmp_path / "cpu.json"
        assert main(["--set", str(EXAMPLE_SET), "--cpu-only", "--output", str(out)]) == 0
        assert os.environ["CUDA_VISIBLE_DEVICES"] == ""
        assert os.environ["LOSEME_USE_CUDA"] == "false"
        assert detect_device() == "cpu"
        assert json.loads(out.read_text())["device"] == "cpu"

    def test_invalid_set_exits_with_error(self, tmp_path, capsys):
        from scripts.eval_search import main
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps({"queries": []}))
        assert main(["--set", str(bad)]) == 2
        assert "no queries" in capsys.readouterr().err
