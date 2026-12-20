"""Embedding worker for the GPU machine (NO-TICKET.gpu-embedding-worker).

Claims parts from the server's queue, chunks and embeds them with the same
chunkers and providers as in-process ingestion, and submits the results
(develop/specs/embedding-worker.md, protocol: develop/specs/embedding-queue.md).
"""
