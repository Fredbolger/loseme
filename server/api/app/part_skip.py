"""The skip check of unchanged document parts (QUEUE-004).

Applied when a part is queued (client scans through POST /queue/add and the
server's Paperless scans) and again when a worker claims parts
(routes/embedding.py). A part already indexed with the same checksum,
extractor name and extractor version is not embedded again, unless its run
re-processes everything.
"""
import logging
from typing import Optional

from storage.metadata_db.document_parts import get_document_part_by_id, mark_document_part_processed
from storage.metadata_db.document_parts_queue import add_document_part_to_queue
from storage.metadata_db.indexing_runs import (
    get_force_reprocess, increment_discovered_count, increment_indexed_count)

logger = logging.getLogger(__name__)

SKIPPED = "skipped"
ADDED = "added_to_queue"
ALREADY_HANDLED = "already_in_queue"


def is_unchanged(old_part: Optional[dict], part: dict) -> bool:
    """Already indexed with the same checksum, extractor name and extractor
    version. The chunker is not compared (ingestion never did)."""
    return (
        old_part is not None
        and old_part.get("checksum") == part["checksum"]
        and old_part.get("extractor_name") == part["extractor_name"]
        and old_part.get("extractor_version") == part["extractor_version"]
    )


def queue_or_skip(part: dict, run_id: str) -> str:
    """Queue a discovered part, or complete it at once if it is unchanged and
    the run does not re-process everything (QUEUE-004).

    Returns SKIPPED, ADDED or ALREADY_HANDLED. Raises the run's discovered
    count for SKIPPED and ADDED, and its indexed count for SKIPPED.
    """
    part_id = part["document_part_id"]
    if not get_force_reprocess(run_id):
        old_part = get_document_part_by_id(part_id)
        if old_part is not None and old_part.get("last_indexed_run_id") == run_id:
            return ALREADY_HANDLED  # skipped earlier in this run: count it once
        if is_unchanged(old_part, part):
            mark_document_part_processed(document_part_id=part_id, run_id=run_id)
            increment_discovered_count(run_id=run_id)
            increment_indexed_count(run_id=run_id)
            logger.debug(f"Skipped unchanged part {part_id} of run {run_id} at queuing")
            return SKIPPED
    if add_document_part_to_queue(part=part, run_id=run_id).get("status") == "already_in_queue":
        return ALREADY_HANDLED
    increment_discovered_count(run_id=run_id)
    return ADDED
