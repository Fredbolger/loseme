"""Embedding protocol for workers (NO-TICKET.embedding-leases).

POST /embedding/claim leases a batch of queued document parts to a worker,
after checking that the worker uses the server's embedding model and chunker
(QUEUE-003) and skipping parts that are already indexed unchanged
(QUEUE-004). Behind the API-key middleware like every non-exempt route.
"""
import functools
import json
import logging
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.app.run_completion import complete_run_if_done
from storage.metadata_db.document_parts import get_document_part_by_id, mark_document_part_processed
from storage.metadata_db.document_parts_queue import claim_document_parts, remove_document_part_from_queue
from storage.metadata_db.indexing_runs import get_force_reprocess, increment_indexed_count

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/embedding", tags=["embedding"])


class ChunkerIdentity(BaseModel):
    name: str
    version: str


class ClaimRequest(BaseModel):
    model: str
    chunker: ChunkerIdentity
    limit: int = Field(default=16, ge=1, le=256)
    lease_seconds: int = Field(default=600, ge=30, le=3600)


# Fields a worker needs to chunk a part (QUEUE-001).
_PART_FIELDS = (
    "document_part_id", "lease_token", "lease_expires_at", "run_id", "text", "checksum",
    "source_type", "source_instance_id", "device_id", "source_path", "unit_locator",
    "content_type", "extractor_name", "extractor_version", "metadata_json",
    "created_at", "updated_at", "scope_json",
)


@functools.cache
def server_identity() -> dict:
    """The server's embedding model and chunker (QUEUE-003). Cached: building
    the semantic chunker loads the embedding model."""
    from loseme_core.config import EMBEDDING_MODEL
    from wiring import build_chunker
    chunker = build_chunker()
    return {"model": EMBEDDING_MODEL,
            "chunker": {"name": str(chunker.name), "version": str(chunker.version)}}


def identity_mismatch(model: str, chunker: ChunkerIdentity) -> Optional[JSONResponse]:
    """A 409 response naming the server's model and chunker if the
    claimant's differ, else None (QUEUE-003)."""
    server = server_identity()
    if model == server["model"] and chunker.model_dump() == server["chunker"]:
        return None
    logger.warning(f"Refused embedding request: claimant uses {model}, {chunker.model_dump()}; server uses {server}")
    return JSONResponse(status_code=409, content={
        "detail": "Embedding model or chunker differs from the server's",
        "server": server,
    })


def is_unchanged(old_part: Optional[dict], part: dict) -> bool:
    """Same rule as the skip check of ingestion: already indexed with the
    same checksum, extractor name and extractor version (QUEUE-004)."""
    return (
        old_part is not None
        and old_part.get("checksum") == part["checksum"]
        and old_part.get("extractor_name") == part["extractor_name"]
        and old_part.get("extractor_version") == part["extractor_version"]
    )


def _skip_unchanged(part: dict, force_by_run: dict) -> bool:
    """Complete an unchanged part without handing it out; True if skipped."""
    run_id = part["run_id"]
    if run_id not in force_by_run:
        force_by_run[run_id] = get_force_reprocess(run_id)
    if force_by_run[run_id] or not is_unchanged(get_document_part_by_id(part["document_part_id"]), part):
        return False
    mark_document_part_processed(document_part_id=part["document_part_id"], run_id=run_id)
    increment_indexed_count(run_id=run_id)
    remove_document_part_from_queue(run_id, part["document_part_id"], part["lease_token"])
    complete_run_if_done(run_id)
    logger.debug(f"Claim skipped unchanged part {part['document_part_id']} of run {run_id}")
    return True


def _to_response_part(part: dict) -> dict:
    out = {key: part.get(key) for key in _PART_FIELDS}
    scope = out.get("scope_json")
    if isinstance(scope, str):
        out["scope_json"] = json.loads(scope) if scope else None
    return out


@router.post("/claim")
def claim(req: ClaimRequest):
    refused = identity_mismatch(req.model, req.chunker)
    if refused is not None:
        return refused

    handed: list = []
    force_by_run: dict = {}
    while len(handed) < req.limit:
        batch = claim_document_parts(req.limit - len(handed), req.lease_seconds)
        if not batch:
            break
        handed.extend(p for p in batch if not _skip_unchanged(p, force_by_run))
    logger.info(f"Leased {len(handed)} parts for {req.lease_seconds} s")
    return {"parts": [_to_response_part(p) for p in handed]}
