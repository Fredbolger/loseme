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

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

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
