"""
Migration 014: lease state for queued document parts
(NO-TICKET.embedding-leases, QUEUE-001, QUEUE-002).

document_parts_queue:
  state            'pending' | 'leased' | 'failed'; existing rows are pending
  lease_token      token of the current lease, NULL when pending
  lease_expires_at UTC ISO timestamp the current lease ends
  lease_count      number of leases handed out for the row

indexing_runs:
  force_reprocess  1 if the run was started with forced re-processing
"""


def _columns(conn, table):
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()}


def run(conn):
    queue = _columns(conn, "document_parts_queue")
    if "state" not in queue:
        conn.execute("ALTER TABLE document_parts_queue ADD COLUMN state TEXT NOT NULL DEFAULT 'pending';")
    if "lease_token" not in queue:
        conn.execute("ALTER TABLE document_parts_queue ADD COLUMN lease_token TEXT;")
    if "lease_expires_at" not in queue:
        conn.execute("ALTER TABLE document_parts_queue ADD COLUMN lease_expires_at TEXT;")
    if "lease_count" not in queue:
        conn.execute("ALTER TABLE document_parts_queue ADD COLUMN lease_count INTEGER NOT NULL DEFAULT 0;")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_queue_state_created "
        "ON document_parts_queue (state, created_at);"
    )

    if "force_reprocess" not in _columns(conn, "indexing_runs"):
        conn.execute("ALTER TABLE indexing_runs ADD COLUMN force_reprocess INTEGER NOT NULL DEFAULT 0;")
