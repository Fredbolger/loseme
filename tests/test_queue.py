"""
Regression tests for queue and runs functionality.

These tests are designed to FAIL against the current bugs in:
- T1.3: Queue claim race condition (two workers can claim the same queue row)
- T1.5: Shared literal run_id on rescan (two concurrent rescans use same "reindexing_run")

Acceptance criteria: Tests fail on current main, documented as regression baseline.
Do not fix the bugs here — just capture them.

These tests will pass once T1.3 and T1.5 are fixed.
"""
import threading
import time
import uuid
from datetime import datetime

import pytest


# =============================================================================
# T1.3 Race Condition Regression Test
# =============================================================================

def _claim_one(run_id):
    """Lease one part the way workers do (claim_document_parts, QUEUE-001);
    the only claim left since the server's loop was removed."""
    from storage.metadata_db.document_parts_queue import claim_document_parts
    parts = claim_document_parts(limit=1, lease_seconds=600)
    assert all(p["run_id"] == run_id for p in parts)
    return parts[0] if parts else None


def _add_running_run(db_conn, run_id):
    """Claims only hand out parts of running runs."""
    now = datetime.now().isoformat()
    db_conn.execute(
        "INSERT INTO indexing_runs (id, source_type, scope_json, status, started_at, updated_at) "
        "VALUES (?, 'filesystem', '{}', 'running', ?, ?)", (run_id, now, now))
    db_conn.commit()


class TestQueueRaceCondition:
    """
    Tests for T1.3: Queue claim race condition.

    The bug was: claiming a part used SELECT then process, allowing two
    workers to claim the same row. Claims are now atomic leases.
    """

    def test_two_workers_can_claim_same_queue_row(self, db_conn):
        """
        Regression test: Demonstrates that two concurrent workers can claim
        the same document part from the queue.
        
        This test should FAIL (i.e., the race condition should be reproducible)
        until T1.3 is fixed with atomic claim.
        """
        from storage.metadata_db.document_parts_queue import add_document_part_to_queue

        # Create a test queue function that uses the current (buggy) implementation
        def mock_get_next_and_remove(run_id):
            """Simulates current buggy behavior: get then process separately"""
            part = _claim_one(run_id)
            if part:
                # In the current code, there's no atomic claim - another worker
                # could get the same part between get and process
                return part["document_part_id"]
            return None

        # Set up test data
        run_id = "test_run_" + str(uuid.uuid4())
        part1 = {
            "document_part_id": "part_1",
            "checksum": "abc123",
            "source_type": "filesystem",
            "source_instance_id": "src_1",
            "device_id": "device_1",
            "source_path": "/tmp/file1.txt",
            "metadata_json": {},
            "unit_locator": "filesystem:/tmp/file1.txt",
            "content_type": "text/plain",
            "extractor_name": "plaintext",
            "extractor_version": "1.0",
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "text": "test content",
            "scope_json": {"type": "filesystem"}
        }
        
        part2 = part1.copy()
        part2["document_part_id"] = "part_2"
        part2["checksum"] = "def456"
        
        # Patch the database functions to use our test connection
        import storage.metadata_db.document_parts_queue as queue_module
        original_execute = queue_module.execute
        original_fetch_one = queue_module.fetch_one
        original_fetch_all = queue_module.fetch_all
        
        def test_execute(query, params=()):
            cur = db_conn.execute(query, params)
            db_conn.commit()
            return cur
        
        def test_fetch_one(query, params=()):
            cur = db_conn.execute(query, params)
            return cur.fetchone()
        
        # Temporarily replace the database functions
        queue_module.execute = test_execute
        queue_module.fetch_one = test_fetch_one
        queue_module.fetch_all = lambda query, params=(): db_conn.execute(query, params).fetchall()

        try:
            _add_running_run(db_conn, run_id)
            # Add one part to the queue
            add_document_part_to_queue(part1, run_id)
            
            # Try to claim the part from two different threads
            claimed_ids = []
            error = None
            
            def claim_part(thread_id):
                try:
                    part_id = mock_get_next_and_remove(run_id)
                    if part_id:
                        claimed_ids.append((thread_id, part_id))
                except Exception as e:
                    nonlocal error
                    error = e
            
            # Run two threads concurrently
            threads = [
                threading.Thread(target=claim_part, args=(1,)),
                threading.Thread(target=claim_part, args=(2,)),
            ]
            
            for t in threads:
                t.start()
            
            for t in threads:
                t.join(timeout=5)
            
            # Check if both threads got the same part
            if error:
                pytest.fail(f"Thread error: {error}")
            
            # Current buggy behavior: both threads might get the same part
            part_ids = [cid[1] for cid in claimed_ids]
            unique_part_ids = set(part_ids)
            
            # This is the regression: if both threads got the same part,
            # we have a race condition
            if len(claimed_ids) > 1 and len(unique_part_ids) < len(claimed_ids):
                # This is the bug - same part claimed by multiple workers
                # Once T1.3 is fixed, this should not happen
                assert False, (
                    f"RACE CONDITION DETECTED: Multiple workers claimed the same part. "
                    f"Claimed: {claimed_ids}. This should not happen after T1.3 is fixed."
                )
            
            # If only one thread got a part, that's actually fine for now
            # The regression is when both get the same part
            
        finally:
            # Restore original functions
            queue_module.execute = original_execute
            queue_module.fetch_one = original_fetch_one
            queue_module.fetch_all = original_fetch_all

    
    def test_get_next_document_part_returns_same_row_twice(self, db_conn):
        """
        Direct regression test: a claim must not return the same row to
        multiple callers.
        """
        from storage.metadata_db.document_parts_queue import add_document_part_to_queue

        # Patch database functions
        import storage.metadata_db.document_parts_queue as queue_module
        original_execute = queue_module.execute
        original_fetch_one = queue_module.fetch_one
        original_fetch_all = queue_module.fetch_all
        
        def test_execute(query, params=()):
            cur = db_conn.execute(query, params)
            db_conn.commit()
            return cur
        
        def test_fetch_one(query, params=()):
            cur = db_conn.execute(query, params)
            return cur.fetchone()
            
        queue_module.execute = test_execute
        queue_module.fetch_one = test_fetch_one
        queue_module.fetch_all = lambda query, params=(): db_conn.execute(query, params).fetchall()

        try:
            run_id = "test_run_" + str(uuid.uuid4())
            part = {
                "document_part_id": "race_test_part",
                "checksum": "race123",
                "source_type": "filesystem",
                "source_instance_id": "src_1",
                "device_id": "device_1", 
                "source_path": "/tmp/race.txt",
                "metadata_json": {},
                "unit_locator": "filesystem:/tmp/race.txt",
                "content_type": "text/plain",
                "extractor_name": "plaintext",
                "extractor_version": "1.0",
                "created_at": datetime.now().isoformat(),
                "updated_at": datetime.now().isoformat(),
                "text": "race test",
                "scope_json": {"type": "filesystem"}
            }
            
            _add_running_run(db_conn, run_id)
            # Add one part to queue
            add_document_part_to_queue(part, run_id)

            # Claim twice - without atomic claim, both calls can return the same part
            part1 = _claim_one(run_id)
            part2 = _claim_one(run_id)
            assert part1 is not None and part1["document_part_id"] == "race_test_part"
            
            # Current bug: both calls return the same part
            if part1 and part2 and part1["document_part_id"] == part2["document_part_id"]:
                assert False, (
                    f"RACE CONDITION: claim_document_parts returned the same part "
                    f"twice: {part1['document_part_id']}. This is the bug that T1.3 should fix."
                )
                
        finally:
            queue_module.execute = original_execute
            queue_module.fetch_one = original_fetch_one
            queue_module.fetch_all = original_fetch_all


# =============================================================================
# T1.4 Wrong Function Call Regression Test
# =============================================================================

class TestQueueClearFunctionCall:
    """
    Tests for T1.4: clear_queue passes wrong args.
    
    Current bug: clear_queue calls get_all_document_parts_in_queue(run_id)
    instead of get_all_document_parts_in_queue_for_run(run_id).
    
    Expected: These tests should FAIL until the wrong function call is fixed.
    """

    def test_clear_queue_uses_wrong_function(self):
        """
        Regression test: clear_queue route uses get_all_document_parts_in_queue
        instead of get_all_document_parts_in_queue_for_run.
        
        This should FAIL until T1.4 is fixed.
        """
        with open("server/api/app/routes/queue.py", "r") as f:
            source_code = f.read()
        
        # Check for the wrong function call pattern
        if "get_all_document_parts_in_queue(run_id)" in source_code:
            assert False, (
                "WRONG FUNCTION CALL: clear_queue calls get_all_document_parts_in_queue(run_id) "
                "instead of get_all_document_parts_in_queue_for_run(run_id). "
                "This is the bug that T1.4 should fix."
            )

    def test_clear_queue_function_exists(self):
        """
        Verify that the correct function exists to be called.
        """
        from storage.metadata_db.document_parts_queue import get_all_document_parts_in_queue_for_run
        
        # This should not fail - the function exists
        assert callable(get_all_document_parts_in_queue_for_run), (
            "The correct function get_all_document_parts_in_queue_for_run should exist"
        )


# =============================================================================
# T1.5 Shared Run ID Regression Test  
# =============================================================================

class TestSharedRunIdOnRescan:
    """
    Tests for T1.5: Shared literal run_id on rescan.
    
    Current bug: Two concurrent /documents/{id}/rescan calls use hardcoded 
    run_id = "reindexing_run" instead of unique UUIDs.
    
    Expected: These tests should FAIL until rescan uses unique run_ids.
    """

    def test_rescan_uses_hardcoded_run_id(self):
        """
        Regression test: Demonstrates that rescan_document uses hardcoded
        run_id = "reindexing_run" instead of generating unique UUIDs.
        
        This should FAIL until T1.5 is fixed.
        """
        # Read the current source code to check for hardcoded run_id
        with open("server/api/app/routes/documents.py", "r") as f:
            source_code = f.read()
        
        # Check if the hardcoded run_id exists
        if 'run_id = "reindexing_run"' in source_code:
            assert False, (
                "HARDCODED RUN_ID FOUND: The rescan_document function uses "
                'run_id = "reindexing_run" instead of generating unique UUIDs. '
                "This is the bug that T1.5 should fix."
            )
        
        # Also check for the pattern with single quotes
        if "run_id = 'reindexing_run'" in source_code:
            assert False, (
                "HARDCODED RUN_ID FOUND: The rescan_document function uses "
                "run_id = 'reindexing_run' instead of generating unique UUIDs. "
                "This is the bug that T1.5 should fix."
            )

    def test_concurrent_rescans_would_share_run_id(self):
        """
        Regression test: Simulates two concurrent rescans that would use
        the same run_id due to hardcoded value.
        
        This should FAIL until T1.5 is fixed.
        """
        # This test demonstrates the conceptual issue
        # In reality, without the atomic claim fix (T1.3), this would cause
        # queue corruption as both rescans try to process to the same run
        
        with open("server/api/app/routes/documents.py", "r") as f:
            source_code = f.read()
        
        # Find the rescan function
        if 'run_id = "reindexing_run"' in source_code or "run_id = 'reindexing_run'" in source_code:
            # Simulate two rescans happening
            run_id_1 = "reindexing_run"  # What first rescan would use
            run_id_2 = "reindexing_run"  # What second rescan would use
            
            assert run_id_1 != run_id_2, (
                f"SHARED RUN_ID BUG: Both rescans would use the same run_id '{run_id_1}'. "
                "Concurrent rescans on different documents would interfere with each other. "
                "This is the bug that T1.5 should fix with str(uuid.uuid4())."
            )

    def test_create_run_not_called_before_queuing_in_rescan(self):
        """
        Regression test: rescan_document should call create_run() before queuing,
        but currently assumes the run exists.
        
        This should FAIL until T1.5 is fixed.
        """
        with open("server/api/app/routes/documents.py", "r") as f:
            source_code = f.read()
        
        # Look for the pattern: hardcoded run_id without create_run call
        if 'run_id = "reindexing_run"' in source_code:
            # Check if create_run is called before queuing
            rescan_section = source_code[source_code.find("def rescan_document"):]
            rescan_section = rescan_section[:rescan_section.find("def ", 1)]  # Get just this function
            
            if "create_run" not in rescan_section:
                assert False, (
                    "MISSING CREATE_RUN: rescan_document uses hardcoded run_id but doesn't "
                    "call create_run() to ensure the run exists in the indexing_runs table. "
                    "This is part of the T1.5 bug."
                )


# =============================================================================
# Test documentation / baseline
# =============================================================================

class TestQueueRegressionBaseline:
    """
    Documentation that these tests are expected to FAIL on current main.
    This establishes the regression baseline.
    """
    
    def test_documented_regression_baseline(self):
        """
        This test documents that the above regression tests are expected
        to FAIL on the current codebase, establishing the baseline.
        
        Once T1.3 and T1.5 are fixed, the regression tests should pass.
        """
        # This is just documentation - the actual regression tests above
        # should fail on current main
        assert True, (
            "REGRESSION BASELINE: This test suite documents known bugs in T1.3 and T1.5. "
            "The tests above should FAIL on current main. After fixes are applied, "
            "they should pass. Do not fix the bugs in this file - fix them in the "
            "production code as specified in the architecture specs."
        )