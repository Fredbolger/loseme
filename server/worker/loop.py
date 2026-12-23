"""The worker loop (WORKER-001 to WORKER-003)."""
import logging
import time
from typing import Any, Callable, Dict, List, Optional

from loseme_core.models import DocumentPart
from loseme_core.version import build_info
from worker.client import EmbeddingClient, IdentityRefused, ServerUnavailable
from worker.config import WorkerConfig

logger = logging.getLogger(__name__)

FIRST_RETRY_SECONDS = 5.0
MAX_RETRY_SECONDS = 300.0       # waits while the server is unavailable grow up to this
REFUSED_WAIT_SECONDS = 300.0    # after a 409 the worker claims nothing for this long


def _floats(values) -> List[float]:
    return [float(v) for v in values]


def to_result_chunk(chunk, embedding, vectors: Dict[str, Any]) -> Dict[str, Any]:
    """A chunk with only the vectors the claim asked for (QUEUE-007), as JSON
    values: numpy arrays become lists, sparse token IDs become strings."""
    out = {
        "id": chunk.id,
        "text": chunk.text or "",
        "index": chunk.index,
        "unit_locator": chunk.unit_locator,
        "metadata": chunk.metadata,
        "dense": _floats(embedding.dense) if embedding.dense is not None else None,
        "sparse": None,
        "colbert": None,
    }
    if vectors.get("sparse") and embedding.sparse:
        out["sparse"] = {str(k): float(v) for k, v in embedding.sparse.items()}
    if vectors.get("colbert") and embedding.colbert_vec is not None:
        out["colbert"] = [_floats(row) for row in embedding.colbert_vec]
    return out


def _document_part(part: Dict[str, Any]) -> DocumentPart:
    return DocumentPart(
        document_part_id=part["document_part_id"],
        checksum=part["checksum"],
        source_type=part["source_type"],
        source_instance_id=part["source_instance_id"],
        device_id=part["device_id"],
        source_path=part["source_path"],
        unit_locator=part["unit_locator"],
        content_type=part["content_type"],
        extractor_name=part["extractor_name"],
        extractor_version=part["extractor_version"],
        metadata_json=part.get("metadata_json") or {},
        created_at=part["created_at"],
        updated_at=part["updated_at"],
        text=part.get("text"),
        scope_json=part.get("scope_json") or {},
    )


class Worker:
    def __init__(self, client: EmbeddingClient, chunker, embedder, config: WorkerConfig,
                 sleep: Callable[[float], None] = time.sleep):
        self.client = client
        self.chunker = chunker
        self.embedder = embedder
        self.config = config
        self.sleep = sleep

    def embed_part(self, part: Dict[str, Any], vectors: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Chunk and embed one part the way in-process ingestion does
        (WORKER-002): one embed_document call per chunk."""
        chunks, _ = self.chunker.chunk(_document_part(part))
        return [to_result_chunk(c, self.embedder.embed_document(c.text or ""), vectors)
                for c in chunks or []]

    def run_once(self) -> int:
        """Claim one batch and submit each part as soon as it is embedded
        (WORKER-001). Returns the number of parts claimed."""
        claimed = self.client.claim(self.config.batch_size, self.config.lease_seconds)
        parts, vectors = claimed.get("parts", []), claimed.get("vectors", {})
        for part in parts:
            part_id = part["document_part_id"]
            try:
                chunks = self.embed_part(part, vectors)
            except Exception:
                # Not submitted: the lease expires and the part returns to
                # the queue, eventually marked failed (QUEUE-002).
                logger.exception(f"Chunking or embedding part {part_id} failed; skipping it")
                continue
            result = self.client.submit(part_id, part["lease_token"], chunks)
            for refusal in result.get("refused", []):
                logger.warning(f"Server refused part {refusal['document_part_id']}: {refusal['reason']}")
            if part_id in result.get("accepted", []):
                logger.info(f"Submitted part {part_id} ({len(chunks)} chunks)")
        return len(parts)

    def run(self, stop: Optional[Callable[[], bool]] = None) -> None:
        """Drain the queue until stopped (WORKER-001), surviving an
        unavailable or refusing server (WORKER-003)."""
        identity = self.client.identity
        own = {**build_info(), "protocol": self.client.protocol}
        logger.info(f"Worker {own['version']} ({own['commit']}), protocol {own['protocol']} started: "
                    f"{identity}, batch {self.config.batch_size}, "
                    f"lease {self.config.lease_seconds} s, server {self.config.api_url}")
        failures = 0
        while stop is None or not stop():
            try:
                claimed = self.run_once()
            except IdentityRefused as e:
                failures = 0
                logger.error(f"Server refused this worker ({e.detail or 'no reason given'}): worker "
                             f"{own['version']} ({own['commit']}), protocol {own['protocol']}, uses model "
                             f"{identity['model']} with chunker {identity['chunker']}; server "
                             f"{e.server.get('version')} ({e.server.get('commit')}), protocol "
                             f"{e.server.get('protocol')}, uses model {e.server.get('model')} with chunker "
                             f"{e.server.get('chunker')}. Retrying in {REFUSED_WAIT_SECONDS:.0f} s")
                self.sleep(REFUSED_WAIT_SECONDS)
                continue
            except ServerUnavailable as e:
                failures += 1
                wait = min(FIRST_RETRY_SECONDS * 2 ** (failures - 1), MAX_RETRY_SECONDS)
                logger.warning(f"Server unavailable ({e}); retrying in {wait:.0f} s")
                self.sleep(wait)
                continue
            failures = 0
            if claimed == 0:
                self.sleep(self.config.poll_seconds)
