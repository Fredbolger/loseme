import json
import traceback
from typing import Optional
from datetime import datetime, timedelta
from storage.metadata_db.db import execute, fetch_one, fetch_all
import logging

logger = logging.getLogger(__name__)

def add_document_part_to_queue(
    part: dict,
    run_id: str,
) -> dict:
    """
    Add a document part to the processing queue.
    This is used for parts that need to be processed asynchronously, such as extracting text from a PDF.
    """
    if check_if_document_part_in_queue(run_id, part["document_part_id"]):
        logger.debug(f"Document part with ID {part['document_part_id']} is already in the queue for run_id {run_id}. Skipping adding to queue.")
        return {"status": "already_in_queue"}

    try:
        logger.debug(f"Queue function - created_at type: {type(part['created_at'])}, value: {part['created_at']}")
        logger.debug(f"Queue function - updated_at type: {type(part['updated_at'])}, value: {part['updated_at']}")

        execute(
            """
            INSERT INTO document_parts_queue (
                run_id,
                document_part_id,
                checksum,
                source_type,
                source_instance_id,
                device_id,
                source_path,
                metadata_json,
                unit_locator,
                content_type,
                extractor_name,
                extractor_version,
                created_at,
                updated_at,
                text,
                scope_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                part["document_part_id"],
                part["checksum"],
                part["source_type"],
                part["source_instance_id"],
                part["device_id"],
                part["source_path"],
                json.dumps(part.get("metadata_json", {})),
                part["unit_locator"],
                part["content_type"],
                part["extractor_name"],
                part["extractor_version"],
                part["created_at"].isoformat() if isinstance(part["created_at"], datetime) else part["created_at"],
                part["updated_at"].isoformat() if isinstance(part["updated_at"], datetime) else part["updated_at"],
                part["text"],
                json.dumps(part.get("scope_json"))
                ),
        )
    except Exception as e:
        logger.error(f"Error in queue function: {str(e)}")
        logger.error(f"Full traceback: {traceback.format_exc()}")
        raise

    return {"status": "added_to_queue"}

# ---------------------------------------------------------------------------
# Leases (NO-TICKET.embedding-leases, QUEUE-001, QUEUE-002)
#
# A row is 'pending', 'leased' (lease_token + lease_expires_at) or 'failed'.
# Claims are single UPDATE ... RETURNING statements: SQLite runs each under
# its write lock, so two claims never take the same row. Each row gets its
# own random token from randomblob(). An expired lease counts as pending,
# unless the row has had MAX_LEASES leases: then it becomes 'failed'.
# Timestamps are UTC ISO strings in one fixed format, so they compare as text.
# ---------------------------------------------------------------------------

LOOP_LEASE_SECONDS = 600
MAX_LEASES = 3

_TS_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"
_RANDOM_LEASE_ID_SQL = "lower(hex(randomblob(16)))"
_CLAIMABLE = (
    "(q.state = 'pending' OR (q.state = 'leased' AND q.lease_expires_at <= :now))"
    " AND q.lease_count < :max_leases"
)


def _utcnow() -> datetime:
    return datetime.utcnow()


def _ts(moment: datetime) -> str:
    return moment.strftime(_TS_FORMAT)


def _part_from_row(row) -> dict:
    part = dict(row)
    part["metadata_json"] = json.loads(part["metadata_json"])
    return part


def _fail_exhausted_leases(now: str, run_id: Optional[str] = None) -> None:
    """Rows whose last allowed lease expired become 'failed' (QUEUE-002)."""
    query = (
        "UPDATE document_parts_queue SET state = 'failed', lease_token = NULL "
        "WHERE state = 'leased' AND lease_expires_at <= ? AND lease_count >= ?"
    )
    params: tuple = (now, MAX_LEASES)
    if run_id is not None:
        query += " AND run_id = ?"
        params += (run_id,)
    # Through fetch_all like the claims, so all lease writes share one path.
    fetch_all(query + " RETURNING id", params)


def claim_document_parts(limit: int, lease_seconds: int, now: Optional[datetime] = None) -> list:
    """Lease up to `limit` claimable parts of running runs that are not asked
    to stop, oldest first (QUEUE-001). Each returned part carries its
    `lease_token` and `lease_expires_at`."""
    now = now or _utcnow()
    now_s = _ts(now)
    _fail_exhausted_leases(now_s)
    rows = fetch_all(
        f"""
        UPDATE document_parts_queue
        SET state = 'leased',
            lease_token = {_RANDOM_LEASE_ID_SQL},
            lease_expires_at = :expires,
            lease_count = lease_count + 1
        WHERE id IN (
            SELECT q.id
            FROM document_parts_queue q
            JOIN indexing_runs r ON r.id = q.run_id
            WHERE r.status = 'running' AND r.stop_requested = 0 AND {_CLAIMABLE}
            ORDER BY q.created_at ASC, q.id ASC
            LIMIT :limit
        )
        RETURNING *
        """,
        {"now": now_s, "expires": _ts(now + timedelta(seconds=lease_seconds)),
         "max_leases": MAX_LEASES, "limit": limit},
    )
    parts = [_part_from_row(r) for r in rows]
    parts.sort(key=lambda p: (p["created_at"], p["id"]))
    return parts


def get_next_document_part_from_queue(run_id: str, lease_seconds: int = LOOP_LEASE_SECONDS,
                                      now: Optional[datetime] = None) -> Optional[dict]:
    """
    Lease the oldest claimable part of a run for the server's indexing loop
    (QUEUE-001). A part leased by someone else is not returned until its
    lease expires; None when nothing is claimable.
    """
    now = now or _utcnow()
    now_s = _ts(now)
    _fail_exhausted_leases(now_s, run_id)
    # fetch_all, not fetch_one: the statement must run to completion before
    # the connection commits.
    rows = fetch_all(
        f"""
        UPDATE document_parts_queue
        SET state = 'leased',
            lease_token = {_RANDOM_LEASE_ID_SQL},
            lease_expires_at = :expires,
            lease_count = lease_count + 1
        WHERE id = (
            SELECT q.id
            FROM document_parts_queue q
            WHERE q.run_id = :run_id AND {_CLAIMABLE}
            ORDER BY q.created_at ASC, q.id ASC
            LIMIT 1
        )
        RETURNING *
        """,
        {"run_id": run_id, "now": now_s, "expires": _ts(now + timedelta(seconds=lease_seconds)),
         "max_leases": MAX_LEASES},
    )
    return _part_from_row(rows[0]) if rows else None


def get_leased_part(document_part_id: str, lease_token: str) -> Optional[dict]:
    """The queue row of a part whose current lease has this token, also after
    the lease expired as long as nobody claimed the part since (QUEUE-005);
    None if the token is stale."""
    row = fetch_one(
        "SELECT * FROM document_parts_queue "
        "WHERE document_part_id = ? AND lease_token = ? AND state = 'leased'",
        (document_part_id, lease_token),
    )
    return _part_from_row(row) if row is not None else None


def count_open_parts(run_id: str) -> int:
    """Parts of a run that are pending or leased (RUNS-002); failed parts
    do not count."""
    row = fetch_one(
        "SELECT COUNT(*) FROM document_parts_queue "
        "WHERE run_id = ? AND state IN ('pending', 'leased')",
        (run_id,),
    )
    return int(row[0]) if row is not None else 0


def remove_document_part_from_queue(run_id: str, document_part_id: str,
                                    lease_token: Optional[str] = None) -> None:
    """
    Remove a document part from the queue after it has been processed. With
    a lease token, only the row still holding that lease is removed.
    """
    if lease_token is None:
        execute(
            "DELETE FROM document_parts_queue WHERE run_id = ? AND document_part_id = ?",
            (run_id, document_part_id),
        )
    else:
        execute(
            "DELETE FROM document_parts_queue "
            "WHERE run_id = ? AND document_part_id = ? AND lease_token = ?",
            (run_id, document_part_id, lease_token),
        )

def get_all_document_parts_in_queue_for_run(run_id: str) -> list:
    """
    Get all document parts currently in the queue for a given run_id.
    This is used for debugging and monitoring purposes to see what parts are still in the queue.
    """
    logger.debug(f"Fetching all document parts in queue for run_id {run_id}")
    rows = fetch_all(
        """
        SELECT *
        FROM document_parts_queue
        WHERE run_id = ?
        """,
        (run_id,)
    )

    parts = []
    if not rows:
        return parts

    for row in rows:
        part = dict(row)
        parts.append(part)
        
    return parts

def get_all_document_parts_in_queue() -> list:
    """
    Get all document parts currently in the queue for a given run_id.
    This is used for debugging and monitoring purposes to see what parts are still in the queue.
    """
    rows = fetch_all(
        """
        SELECT *
        FROM document_parts_queue
        """
    )

    parts = []
    if not rows:
        return parts

    for row in rows:
        part = dict(row)
        part["metadata_json"] = json.loads(part["metadata_json"])
        parts.append(part)
        
    return parts

def clear_queue_for_run(run_id: str) -> None:
    """
    Clear all document parts from the queue for a given run_id.
    This is used for debugging and monitoring purposes to clear the queue if needed.
    """
    execute(
        """
        DELETE FROM document_parts_queue
        WHERE run_id = ?
        """,
        (run_id,)
    )

def clear_all_queues() -> None:
    """
    Clear all document parts from the queue across all run_ids.
    This is used for debugging and monitoring purposes to clear all queues if needed.
    """
    execute(
        """
        DELETE FROM document_parts_queue
        """
    )

def check_if_document_part_in_queue(run_id: str, document_part_id: str) -> bool:
    """
    Check if a specific document part is currently in the queue for a given run_id.
    This can be used to avoid adding duplicate parts to the queue.
    """
    row = fetch_one(
        """
        SELECT 1
        FROM document_parts_queue
        WHERE run_id = ? AND document_part_id = ?
        """,
        (run_id, document_part_id)
    )

    return row is not None
