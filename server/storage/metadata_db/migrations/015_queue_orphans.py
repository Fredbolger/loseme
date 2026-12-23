"""
Migration 015: remove queued parts whose run no longer exists
(NO-TICKET.pending-embedding-status, RUNS-005).

Deleting runs used to leave their queue rows behind. No worker can claim
them (claims need a running run) and no resume reaches them. Their
documents are queued again by the next scan of their source.
"""
import logging

logger = logging.getLogger(__name__)


def run(conn):
    cur = conn.execute(
        "DELETE FROM document_parts_queue "
        "WHERE run_id NOT IN (SELECT id FROM indexing_runs);"
    )
    logger.info(f"Migration 015: removed {cur.rowcount} queued parts of deleted runs")
