"""
Copy dense and sparse vectors from the hybrid collection into the
dense-sparse collection, without computing embeddings
(change NO-TICKET.dense-sparse-collection, SEARCH-002).

    python -m scripts.migrate_dense_sparse [--resume] [--batch-size N]

- Point IDs, dense vectors, sparse vectors and payloads are copied as they
  are; ColBERT vectors are left behind. The source collection is only read.
- Upserts by ID make a re-run safe: it copies everything again without
  creating duplicates.
- After each batch the scroll offset is written to a progress file, so
  `--resume` continues after the last completed batch. The file is removed
  when the copy completes.
- Run it with the server stopped or idle: chunks added to the source during
  the copy are only picked up by a later run.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Callable, Optional

from qdrant_client import QdrantClient, models

from storage.vector_db.qdrant_store_dense_sparse import COLLECTION as TARGET_COLLECTION
from storage.vector_db.qdrant_store_dense_sparse import ensure_collection

SOURCE_COLLECTION = "chunks"
DEFAULT_BATCH_SIZE = 256
DEFAULT_PROGRESS_FILE = Path("/var/lib/loseme/metadata/migrate_dense_sparse.offset")


def _read_offset(progress_file: Path):
    if not progress_file.exists():
        return None
    return json.loads(progress_file.read_text())["offset"]


def _write_offset(progress_file: Path, offset) -> None:
    progress_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = progress_file.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": offset}))
    tmp.replace(progress_file)


def migrate(
    client: QdrantClient,
    source: str = SOURCE_COLLECTION,
    target: str = TARGET_COLLECTION,
    batch_size: int = DEFAULT_BATCH_SIZE,
    progress_file: Path = DEFAULT_PROGRESS_FILE,
    resume: bool = False,
    out: Callable[[str], None] = print,
) -> dict:
    """Copy all points of `source` into `target`; return counts."""
    if not client.collection_exists(source):
        raise ValueError(f"source collection '{source}' does not exist")
    ensure_collection(client, target)

    offset = _read_offset(progress_file) if resume else None
    if resume and offset is not None:
        out(f"resuming after saved offset {offset}")

    copied = skipped = 0
    while True:
        points, next_offset = client.scroll(
            collection_name=source,
            limit=batch_size,
            offset=offset,
            with_payload=True,
            with_vectors=["dense", "sparse"],
        )
        batch = []
        for p in points:
            vectors = p.vector or {}
            if "dense" not in vectors or "sparse" not in vectors:
                skipped += 1
                continue
            batch.append(models.PointStruct(
                id=p.id,
                vector={"dense": vectors["dense"], "sparse": vectors["sparse"]},
                payload=p.payload,
            ))
        if batch:
            client.upsert(collection_name=target, points=batch)
        copied += len(batch)
        if next_offset is None:
            break
        _write_offset(progress_file, next_offset)
        offset = next_offset
        out(f"copied {copied} points so far")

    if progress_file.exists():
        progress_file.unlink()

    counts = {
        "copied": copied,
        "skipped": skipped,
        "source_count": client.count(collection_name=source, exact=True).count,
        "target_count": client.count(collection_name=target, exact=True).count,
    }
    out(f"copied {copied} points this run, skipped {skipped} without dense or sparse vector")
    out(f"'{source}': {counts['source_count']} points, '{target}': {counts['target_count']} points")
    return counts


def main(argv: Optional[list[str]] = None, client: Optional[QdrantClient] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--source", default=SOURCE_COLLECTION)
    parser.add_argument("--target", default=TARGET_COLLECTION)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--progress-file", type=Path, default=DEFAULT_PROGRESS_FILE)
    parser.add_argument("--resume", action="store_true",
                        help="continue after the last completed batch of an interrupted run")
    args = parser.parse_args(argv)

    if client is None:
        client = QdrantClient(url=os.environ.get("QDRANT_URL", "http://qdrant:6333"), timeout=120)
    try:
        migrate(client, args.source, args.target, args.batch_size, args.progress_file, args.resume)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
