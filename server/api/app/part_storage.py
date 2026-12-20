"""Replacing the chunks of a document part (NO-TICKET.embedding-leases).

Shared by in-process ingestion (`routes/ingest.py`), which chunks and embeds
the part itself, and by the results route (`routes/embedding.py`), which
receives chunks and vectors from a worker (QUEUE-005).
"""
import json
import logging
from typing import List, Optional

from api.app.cache import distribution_cache
from loseme_core.domain import EmbeddingOutput
from loseme_core.models import Chunk
from storage.metadata_db.document_parts import mark_document_part_processed, upsert_document_part
from storage.metadata_db.indexing_runs import increment_indexed_count

logger = logging.getLogger(__name__)

MAX_ADD_ATTEMPTS = 3

# Columns of document_parts taken from the queued or ingested part.
_PART_COLUMNS = (
    "document_part_id", "checksum", "source_type", "source_instance_id", "device_id",
    "source_path", "unit_locator", "content_type", "extractor_name", "extractor_version",
    "metadata_json", "created_at", "updated_at", "text", "scope_json",
)


def _add_with_retries(store, chunk: Chunk, embedding: EmbeddingOutput) -> None:
    for attempt in range(1, MAX_ADD_ATTEMPTS + 1):
        try:
            store.add(chunk, embedding)
            return
        except Exception as e:
            if attempt == MAX_ADD_ATTEMPTS:
                logger.error(f"Failed to add chunk with ID {chunk.id} after {MAX_ADD_ATTEMPTS} attempts: {e}")
                raise
            logger.warning(f"Error adding chunk with ID {chunk.id} (attempt {attempt}): {e}. Retrying...")


def replace_part_chunks(store, part: dict, run_id: str, chunks: List[Chunk],
                        embeddings: List[EmbeddingOutput], chunker_name: str,
                        chunker_version: str, old_part: Optional[dict]) -> List[str]:
    """Remove the part's previous chunks, record the part, store the new
    chunks with their vectors, mark the part processed in the run with the
    new chunk IDs and raise the run's indexed count. Returns the chunk IDs.

    Dequeuing and run completion are left to the caller.
    """
    if old_part:
        old_chunk_ids = old_part.get("chunk_ids")
        if old_chunk_ids is None:
            logger.warning(f"Existing document part with ID {part['document_part_id']} has no chunk_ids. Skipping chunk removal.")
        else:
            # The metadata DB stores the IDs as a JSON list; passed on as a
            # string, the Qdrant stores would delete per character instead.
            if isinstance(old_chunk_ids, str):
                old_chunk_ids = json.loads(old_chunk_ids)
            if old_chunk_ids:
                store.remove_chunks(chunk_ids=old_chunk_ids)

    record = {key: part.get(key) for key in _PART_COLUMNS}
    record.update(chunker_name=chunker_name, chunker_version=chunker_version)
    upsert_document_part(part=record, run_id=run_id)

    for chunk, embedding in zip(chunks, embeddings, strict=True):
        _add_with_retries(store, chunk, embedding)

    chunk_ids = [c.id for c in chunks]
    mark_document_part_processed(run_id=run_id, document_part_id=part["document_part_id"], chunk_ids=chunk_ids)
    increment_indexed_count(run_id=run_id)
    distribution_cache.invalidate_prefix("distribution:")
    return chunk_ids
