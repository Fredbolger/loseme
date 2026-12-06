"""
Search evaluation: measure hit rate, MRR and latency of the search path
against a personal evaluation set (change NO-TICKET.search-eval-set).

Eval set (JSON, default eval/search_eval.local.json, git-ignored):

    {"queries": [
        {"id": "tax-2024", "query": "Steuerbescheid 2024",
         "expected": ["Steuer/2024/Bescheid"], "lang": "de"}
    ]}

A result matches a query if any `expected` fragment is a substring of the
result's source_path. This module holds the pure parts (loading, matching,
metrics, comparison); they need no model and no vector store.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

DEFAULT_K = 10
HIT_KS = (1, 5, 10)


class EvalSetError(ValueError):
    """The evaluation set file is malformed."""


@dataclass(frozen=True)
class EvalQuery:
    id: str
    query: str
    expected: tuple[str, ...]
    lang: Optional[str] = None


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def parse_eval_set(data: Any) -> list[EvalQuery]:
    """Validate the decoded JSON of an eval set and return its queries."""
    if not isinstance(data, dict) or not isinstance(data.get("queries"), list):
        raise EvalSetError('eval set must be an object with a "queries" list')
    if not data["queries"]:
        raise EvalSetError("eval set contains no queries")

    queries: list[EvalQuery] = []
    seen: set[str] = set()
    for index, entry in enumerate(data["queries"]):
        label = f"entry {index + 1}"
        if not isinstance(entry, dict):
            raise EvalSetError(f"{label}: must be an object")
        qid = entry.get("id")
        if isinstance(qid, str) and qid.strip():
            label = f"entry {index + 1} (id {qid!r})"
        else:
            raise EvalSetError(f"{label}: missing or empty \"id\"")
        if qid in seen:
            raise EvalSetError(f"{label}: duplicate id")
        seen.add(qid)

        query = entry.get("query")
        if not isinstance(query, str) or not query.strip():
            raise EvalSetError(f"{label}: missing or empty \"query\"")

        expected = entry.get("expected")
        if (not isinstance(expected, list) or not expected
                or not all(isinstance(e, str) and e.strip() for e in expected)):
            raise EvalSetError(f"{label}: \"expected\" must be a non-empty list of non-empty strings")

        lang = entry.get("lang")
        if lang is not None and not isinstance(lang, str):
            raise EvalSetError(f"{label}: \"lang\" must be a string")

        queries.append(EvalQuery(id=qid, query=query, expected=tuple(expected), lang=lang))
    return queries


def load_eval_set(path: str | Path) -> list[EvalQuery]:
    """Read and validate an eval set file."""
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise EvalSetError(f"{path}: invalid JSON: {e}") from e
    try:
        return parse_eval_set(data)
    except EvalSetError as e:
        raise EvalSetError(f"{path}: {e}") from e


# ---------------------------------------------------------------------------
# Matching and metrics
# ---------------------------------------------------------------------------

def matches(source_path: Optional[str], expected: Iterable[str]) -> bool:
    """True if any expected fragment is a substring of the source path."""
    if not source_path:
        return False
    return any(fragment in source_path for fragment in expected)


def first_match_rank(source_paths: Sequence[Optional[str]], expected: Iterable[str],
                     k: int = DEFAULT_K) -> Optional[int]:
    """1-based rank of the first of the top-k results that matches, or None."""
    expected = tuple(expected)
    for rank, path in enumerate(source_paths[:k], start=1):
        if matches(path, expected):
            return rank
    return None


def aggregate_ranks(ranks: Sequence[Optional[int]], k: int = DEFAULT_K) -> dict[str, float]:
    """hit@1/5/10 (share of queries with a match within the cut-off) and MRR@k."""
    n = len(ranks)
    if n == 0:
        raise ValueError("no queries to aggregate")
    out: dict[str, float] = {}
    for cut in HIT_KS:
        out[f"hit@{cut}"] = sum(1 for r in ranks if r is not None and r <= cut) / n
    out[f"mrr@{k}"] = sum(1.0 / r for r in ranks if r is not None and r <= k) / n
    return out


def percentile(values: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile (pct in 0..100)."""
    if not values:
        raise ValueError("no values")
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[index]


def latency_stats(timings_s: Sequence[float]) -> dict[str, float]:
    """p50, p95 and max of per-query latencies, in milliseconds."""
    return {
        "latency_p50_ms": percentile(timings_s, 50) * 1000,
        "latency_p95_ms": percentile(timings_s, 95) * 1000,
        "latency_max_ms": max(timings_s) * 1000,
    }


def per_language(queries: Sequence[EvalQuery], ranks: Sequence[Optional[int]],
                 k: int = DEFAULT_K) -> dict[str, dict[str, float]]:
    """Aggregates per `lang` value (queries without lang are left out)."""
    groups: dict[str, list[Optional[int]]] = {}
    for q, r in zip(queries, ranks):
        if q.lang:
            groups.setdefault(q.lang, []).append(r)
    return {lang: aggregate_ranks(rs, k) for lang, rs in sorted(groups.items())}


# ---------------------------------------------------------------------------
# Comparison of two reports
# ---------------------------------------------------------------------------

def _hit(rank: Optional[int], k: int) -> bool:
    return rank is not None and rank <= k


def compare_reports(old: dict, new: dict, k: int = DEFAULT_K) -> dict:
    """Aggregate differences (new - old) and queries that gained or lost a hit at k."""
    old_agg, new_agg = old.get("aggregates", {}), new.get("aggregates", {})
    diffs = {
        key: {"old": old_agg[key], "new": new_agg[key], "diff": new_agg[key] - old_agg[key]}
        for key in sorted(old_agg.keys() & new_agg.keys())
        if isinstance(old_agg[key], (int, float)) and isinstance(new_agg[key], (int, float))
    }
    old_ranks = {q["id"]: q.get("rank") for q in old.get("queries", [])}
    new_ranks = {q["id"]: q.get("rank") for q in new.get("queries", [])}
    common = sorted(old_ranks.keys() & new_ranks.keys())
    return {
        "aggregates": diffs,
        "gained": [qid for qid in common if not _hit(old_ranks[qid], k) and _hit(new_ranks[qid], k)],
        "lost": [qid for qid in common if _hit(old_ranks[qid], k) and not _hit(new_ranks[qid], k)],
        "only_in_old": sorted(old_ranks.keys() - new_ranks.keys()),
        "only_in_new": sorted(new_ranks.keys() - old_ranks.keys()),
    }


def format_comparison(comparison: dict, k: int = DEFAULT_K) -> str:
    """Human-readable comparison for the terminal."""
    lines = ["metric               old        new        diff"]
    for key, v in comparison["aggregates"].items():
        lines.append(f"{key:<18} {v['old']:>9.3f} {v['new']:>10.3f} {v['diff']:>+10.3f}")
    lines.append(f"gained a hit@{k}: {', '.join(comparison['gained']) or '-'}")
    lines.append(f"lost a hit@{k}:   {', '.join(comparison['lost']) or '-'}")
    if comparison["only_in_old"] or comparison["only_in_new"]:
        lines.append(f"only in old: {', '.join(comparison['only_in_old']) or '-'}; "
                     f"only in new: {', '.join(comparison['only_in_new']) or '-'}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Runner (M2): the live search path
# ---------------------------------------------------------------------------

DEFAULT_SET = Path("eval/search_eval.local.json")
DEFAULT_REPORT_DIR = Path("eval/reports")

EmbedFn = Callable[[str], Any]
SearchFn = Callable[[Any, int], list]


def force_cpu_only() -> None:
    """Hide all GPUs from this process. Must run before torch/models load.

    LOSEME_USE_CUDA=false alone is not enough: the BGE-M3 provider computes
    its device but does not pass it to the model.
    """
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    os.environ["LOSEME_USE_CUDA"] = "false"


def detect_device() -> str:
    """'cuda' if torch sees a GPU, else 'cpu'."""
    if os.environ.get("CUDA_VISIBLE_DEVICES") == "":
        return "cpu"
    try:
        import torch
    except ImportError:
        return "cpu"
    return "cuda" if torch.cuda.is_available() else "cpu"


def git_commit() -> str:
    """Commit of the code under test: $LOSEME_GIT_COMMIT, else git, else 'unknown'."""
    if os.environ.get("LOSEME_GIT_COMMIT"):
        return os.environ["LOSEME_GIT_COMMIT"]
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=5, cwd=Path(__file__).resolve().parent)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def count_points(store: Any) -> Optional[int]:
    """Number of chunks in the vector store, if the store can tell."""
    client = getattr(store, "client", None)
    if client is not None:
        collection = getattr(sys.modules.get(type(store).__module__), "COLLECTION", None)
        if collection:
            try:
                return int(client.count(collection_name=collection, exact=True).count)
            except Exception:
                return None
    data = getattr(store, "_data", None)
    return len(data) if isinstance(data, list) else None


def run_queries(queries: Sequence[EvalQuery], embed: EmbedFn, search: SearchFn,
                k: int = DEFAULT_K, warmup: bool = True,
                clock: Callable[[], float] = time.perf_counter) -> tuple[list[dict], list[float]]:
    """Embed and search every query; return per-query results and timings (s).

    One untimed warm-up query runs first so lazy initialisation is not
    counted as search latency.
    """
    if warmup and queries:
        search(embed(queries[0].query), k)

    results: list[dict] = []
    timings: list[float] = []
    for q in queries:
        start = clock()
        hits = search(embed(q.query), k)
        timings.append(clock() - start)
        paths = [h.get("source_path") for h in hits[:k]]
        results.append({
            "id": q.id,
            "lang": q.lang,
            "rank": first_match_rank(paths, q.expected, k),
            "top_paths": paths,
        })
    return results, timings


def build_report(queries: Sequence[EvalQuery], results: Sequence[dict], timings: Sequence[float],
                 *, k: int, device: str, model_load_s: Optional[float], embedding_model: str,
                 vector_storage: str, point_count: Optional[int], commit: str) -> dict:
    ranks = [r["rank"] for r in results]
    aggregates = {**aggregate_ranks(ranks, k), **latency_stats(timings)}
    if model_load_s is not None:
        aggregates["model_load_ms"] = model_load_s * 1000
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git_commit": commit,
        "embedding_model": embedding_model,
        "vector_storage": vector_storage,
        "point_count": point_count,
        "device": device,
        "k": k,
        "query_count": len(queries),
        "aggregates": aggregates,
        "per_language": per_language(queries, ranks, k),
        "queries": [dict(r, latency_ms=t * 1000) for r, t in zip(results, timings)],
    }


def format_report(report: dict) -> str:
    a = report["aggregates"]
    k = report["k"]
    mrr_key = f"mrr@{k}"
    lines = [
        f"{report['query_count']} queries, k={k}, device={report['device']}, "
        f"model={report['embedding_model']}, storage={report['vector_storage']}, "
        f"points={report['point_count']}, commit={report['git_commit']}",
        f"hit@1 {a['hit@1']:.3f}  hit@5 {a['hit@5']:.3f}  hit@10 {a['hit@10']:.3f}  "
        f"{mrr_key} {a[mrr_key]:.3f}",
        f"latency p50 {a['latency_p50_ms']:.0f} ms  p95 {a['latency_p95_ms']:.0f} ms  "
        f"max {a['latency_max_ms']:.0f} ms"
        + (f"  (model load {a['model_load_ms']:.0f} ms)" if "model_load_ms" in a else ""),
    ]
    for lang, agg in report["per_language"].items():
        lines.append(f"  {lang}: hit@10 {agg['hit@10']:.3f}  {mrr_key} {agg[mrr_key]:.3f}")
    misses = [q["id"] for q in report["queries"] if q["rank"] is None]
    lines.append(f"no hit in top {k}: {', '.join(misses) or '-'}")
    return "\n".join(lines)


def evaluate(queries: Sequence[EvalQuery], k: int = DEFAULT_K, device: Optional[str] = None) -> dict:
    """Run the eval set through the same search path as POST /search.

    Calls the route's internal search function directly, so no search
    session, message or cache entry is written.
    """
    from loseme_core.config import EMBEDDING_MODEL, VECTOR_STORAGE
    from storage.vector_db.runtime import get_embedding_provider
    import api.app.routes.search as search_route

    start = time.perf_counter()
    provider = get_embedding_provider()
    model_load_s = time.perf_counter() - start

    results, timings = run_queries(queries, provider.embed_query, search_route._run_vector_search, k)
    return build_report(
        queries, results, timings, k=k,
        device=device or detect_device(),
        model_load_s=model_load_s,
        embedding_model=EMBEDDING_MODEL,
        vector_storage=VECTOR_STORAGE,
        point_count=count_points(search_route.get_vector_store()),
        commit=git_commit(),
    )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.eval_search",
        description="Measure search quality (hit@k, MRR) and latency on an evaluation set.",
    )
    parser.add_argument("--set", type=Path, default=DEFAULT_SET,
                        help=f"eval set JSON (default {DEFAULT_SET})")
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="results per query (default 10)")
    parser.add_argument("--cpu-only", action="store_true",
                        help="hide all GPUs before loading any model")
    parser.add_argument("--output", type=Path,
                        help=f"report path (default {DEFAULT_REPORT_DIR}/<timestamp>-<device>.json)")
    parser.add_argument("--compare", type=Path, metavar="OLD_REPORT",
                        help="compare the new report with an earlier one")
    args = parser.parse_args(argv)

    if args.cpu_only:
        force_cpu_only()  # before anything imports torch

    try:
        queries = load_eval_set(args.set)
    except (OSError, EvalSetError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    report = evaluate(queries, k=args.k, device="cpu" if args.cpu_only else None)

    output = args.output or DEFAULT_REPORT_DIR / (
        datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{report['device']}.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(format_report(report))
    print(f"report written to {output}")
    if args.compare:
        old = json.loads(args.compare.read_text(encoding="utf-8"))
        print()
        print(format_comparison(compare_reports(old, report, args.k), args.k))
    return 0


if __name__ == "__main__":
    sys.exit(main())
