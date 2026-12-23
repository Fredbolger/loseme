"""Embedding protocol for workers (NO-TICKET.embedding-leases).

GET /embedding/status reports the backlog and the last claim (QUEUE-008).
POST /embedding/claim leases a batch of queued document parts to a worker,
after checking that the worker uses the server's embedding model and chunker
(QUEUE-003) and skipping parts that are already indexed unchanged
(QUEUE-004). POST /embedding/results stores the chunks and vectors of parts
whose lease the worker still holds (QUEUE-005). Behind the API-key
middleware like every non-exempt route.
"""
import functools
import json
import logging
from datetime import datetime, timezone
from typing import Dict, List, Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from api.app.part_skip import is_unchanged
from api.app.part_storage import replace_part_chunks
from api.app.run_completion import complete_run_if_done
from loseme_core.domain import EmbeddingOutput
from loseme_core.models import Chunk
from loseme_core.version import PROTOCOL, build_info
from storage.metadata_db.document_parts import get_document_part_by_id, mark_document_part_processed
from storage.metadata_db.document_parts_queue import (
    claim_document_parts, count_backlog, get_leased_part, remove_document_part_from_queue)
from storage.metadata_db.indexing_runs import get_force_reprocess, increment_indexed_count

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/embedding", tags=["embedding"])

# When a worker last claimed, refused claims excluded (QUEUE-008). In memory
# only: None after a restart until the next claim, which comes within the
# worker's poll interval.
_last_claim_at: Optional[datetime] = None


class ChunkerIdentity(BaseModel):
    name: str
    version: str


class ClaimRequest(BaseModel):
    model: str
    chunker: ChunkerIdentity
    protocol: Optional[int] = None  # VER-002; workers before it send none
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


def identity_mismatch(model: str, chunker: ChunkerIdentity,
                      protocol: Optional[int] = PROTOCOL) -> Optional[JSONResponse]:
    """A 409 response naming the server's model, chunker, version, commit
    and protocol if the claimant's model, chunker (QUEUE-003) or protocol
    (VER-002) differ, else None."""
    server = server_identity()
    if protocol != PROTOCOL:
        detail = "Protocol differs from the server's"
    elif model != server["model"] or chunker.model_dump() != server["chunker"]:
        detail = "Embedding model or chunker differs from the server's"
    else:
        return None
    server = {**server, **build_info()}
    logger.warning(f"Refused embedding request ({detail}): claimant uses {model}, {chunker.model_dump()}, "
                   f"protocol {protocol}; server uses {server}")
    return JSONResponse(status_code=409, content={"detail": detail, "server": server})


def _skip_unchanged(part: dict, force_by_run: dict) -> bool:
    """Complete an unchanged part without handing it out; True if skipped.
    The same check also runs when parts are queued (part_skip.queue_or_skip);
    here it catches parts indexed since they were queued (QUEUE-004)."""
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
    refused = identity_mismatch(req.model, req.chunker, req.protocol)
    if refused is not None:
        return refused

    global _last_claim_at
    _last_claim_at = datetime.now(timezone.utc)
    handed: list = []
    force_by_run: dict = {}
    while len(handed) < req.limit:
        batch = claim_document_parts(req.limit - len(handed), req.lease_seconds)
        if not batch:
            break
        handed.extend(p for p in batch if not _skip_unchanged(p, force_by_run))
    logger.info(f"Leased {len(handed)} parts for {req.lease_seconds} s")
    # QUEUE-007: what each chunk of a result must carry, so workers send
    # no vectors the storage mode discards.
    return {"parts": [_to_response_part(p) for p in handed],
            "vectors": vector_requirements()}


@router.get("/status")
def status():
    """The embedding backlog over all runs and the last claim (QUEUE-008)."""
    return {**count_backlog(),
            "last_claim_at": _last_claim_at.isoformat() if _last_claim_at else None}


# --- POST /embedding/results (QUEUE-005) ------------------------------------

class ResultChunk(BaseModel):
    id: str = Field(min_length=1)
    text: str = ""
    index: int = Field(ge=0)
    unit_locator: str
    metadata: dict = {}
    dense: Optional[List[float]] = None
    sparse: Optional[Dict[int, float]] = None  # {token id: weight}; JSON keys are digit strings
    colbert: Optional[List[List[float]]] = None


class PartResult(BaseModel):
    document_part_id: str
    lease_token: str
    chunks: List[ResultChunk]


class ResultsRequest(BaseModel):
    model: str
    chunker: ChunkerIdentity
    protocol: Optional[int] = None  # VER-002
    parts: List[PartResult] = Field(max_length=256)


def vector_requirements() -> dict:
    """What each chunk's vectors must contain in the configured storage
    mode: the dense size, and whether sparse and per-token vectors are
    needed (QUEUE-005)."""
    from loseme_core import config
    from storage.vector_db import runtime
    mode = config.VECTOR_STORAGE
    if mode == "qdrant-dense-sparse":
        from storage.vector_db.qdrant_store_dense_sparse import VECTOR_SIZE
        return {"dense": VECTOR_SIZE, "sparse": True, "colbert": False}
    if mode == "in-memory":
        return {"dense": runtime.get_vector_store().dimension(), "sparse": False, "colbert": False}
    from wiring import build_embedding_provider
    size = build_embedding_provider().dimension()
    if mode == "qdrant-hybrid":
        return {"dense": size, "sparse": True, "colbert": True}
    return {"dense": size, "sparse": False, "colbert": False}


def vector_problem(chunks: List[ResultChunk], needs: dict) -> Optional[str]:
    """Why the chunks' vectors do not fit the storage mode, or None."""
    for chunk in chunks:
        if not chunk.dense:
            return f"chunk {chunk.id}: dense vector missing"
        if len(chunk.dense) != needs["dense"]:
            return f"chunk {chunk.id}: dense size {len(chunk.dense)}, expected {needs['dense']}"
        if needs["sparse"] and not chunk.sparse:
            return f"chunk {chunk.id}: sparse vector missing"
        if needs["colbert"] and not chunk.colbert:
            return f"chunk {chunk.id}: per-token vectors missing"
    return None


def _store_result(store, queued: dict, result: PartResult) -> None:
    """Replace the part's chunks with the worker's and complete the part."""
    part_id, run_id = queued["document_part_id"], queued["run_id"]
    scope = queued.get("scope_json")
    part = {**queued, "scope_json": json.loads(scope) if isinstance(scope, str) and scope else scope}
    chunks = [
        Chunk(id=c.id, text=c.text, index=c.index, unit_locator=c.unit_locator, metadata=c.metadata,
              document_part_id=part_id, source_type=queued["source_type"],
              source_path=queued["source_path"], device_id=queued["device_id"])
        for c in result.chunks
    ]
    embeddings = [EmbeddingOutput(dense=c.dense, sparse=c.sparse, colbert_vec=c.colbert)
                  for c in result.chunks]
    server = server_identity()["chunker"]
    replace_part_chunks(store, part, run_id, chunks, embeddings,
                        chunker_name=server["name"], chunker_version=server["version"],
                        old_part=get_document_part_by_id(part_id))
    remove_document_part_from_queue(run_id, part_id, result.lease_token)
    complete_run_if_done(run_id)


@router.post("/results")
def results(req: ResultsRequest):
    refused_identity = identity_mismatch(req.model, req.chunker, req.protocol)
    if refused_identity is not None:
        return refused_identity

    from storage.vector_db import runtime
    store = runtime.get_vector_store()
    needs = vector_requirements()
    accepted: list = []
    refused: list = []
    for result in req.parts:
        part_id = result.document_part_id
        queued = get_leased_part(part_id, result.lease_token)
        if queued is None:
            refused.append({"document_part_id": part_id, "reason": "stale lease token"})
            continue
        problem = vector_problem(result.chunks, needs)
        if problem is not None:
            refused.append({"document_part_id": part_id, "reason": problem})
            continue
        try:
            _store_result(store, queued, result)
        except Exception as e:
            logger.error(f"Storing the result for part {part_id} failed: {e}")
            refused.append({"document_part_id": part_id, "reason": f"storage error: {e}"})
            continue
        accepted.append(part_id)
    logger.info(f"Results: {len(accepted)} accepted, {len(refused)} refused")
    return {"accepted": accepted, "refused": refused}
