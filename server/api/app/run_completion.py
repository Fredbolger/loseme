"""Completing indexing runs (NO-TICKET.embedding-leases, RUNS-002).

A run completes once its discovery has stopped and none of its parts is
pending or leased, whoever processed the last part: the server's indexing
loop, a worker's result, or the end of discovery itself.
"""
import logging

from storage.metadata_db.document_parts import get_stale_parts, remove_document_parts_by_id
from storage.metadata_db.document_parts_queue import count_open_parts
from storage.metadata_db.indexing_runs import load_run_by_id, stop_indexing, update_status

logger = logging.getLogger(__name__)


def _empty_cuda_cache() -> None:
    try:
        import torch
    except ImportError:
        return
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def cleanup_run(run_id: str) -> None:
    """Remove the chunks of documents not seen again in the run's scope and
    mark the run completed."""
    stop_indexing(run_id)
    stale_document_ids, stale_chunk_ids = get_stale_parts(run_id=run_id)
    from storage.vector_db.runtime import get_vector_store
    chunk_ids_flattened = [chunk_id for sublist in stale_chunk_ids for chunk_id in sublist]
    if len(chunk_ids_flattened) > 0:
        get_vector_store().remove_chunks(chunk_ids_flattened)
        remove_document_parts_by_id(stale_document_ids)
    update_status(run_id, "completed")
    _empty_cuda_cache()
    logger.info(f"Indexing run {run_id} completed.")


def run_is_done(run) -> bool:
    """Discovery stopped and nothing of the run is pending or leased."""
    return (not run.is_discovering) and count_open_parts(run.id) == 0


def complete_run_if_done(run_id: str) -> bool:
    """Complete a running run whose parts are all done (RUNS-002). Returns
    True if the run is completed afterwards."""
    run = load_run_by_id(run_id)
    if run is None:
        return False
    if run.status == "completed":
        return True
    if run.status != "running" or run.stop_requested or not run_is_done(run):
        return False
    cleanup_run(run_id)
    return True
