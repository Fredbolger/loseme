"""Qdrant store with BGE-M3 dense and sparse vectors, without ColBERT.

Search fuses a dense and a sparse nearest-neighbour search by weighted
reciprocal rank fusion (SEARCH-001). No per-token vectors are stored; see
decision NO-TICKET.vector-storage-size.
"""
import io
import logging
import os
import uuid
from typing import List, Optional, Tuple

from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from loseme_core.domain import EmbeddingOutput
from loseme_core.models import Chunk
from storage.vector_db.sparse import to_qdrant_sparse
from storage.vector_db.vector_store import VectorStore

COLLECTION = "chunks_dense_sparse"
VECTOR_SIZE = 1024  # BGE-M3 dense
DENSE_WEIGHT = 0.5
SPARSE_WEIGHT = 0.3
DENSE_SEARCH_PARAMS = models.SearchParams(
    exact=True, quantization=models.QuantizationSearchParams(ignore=True))

logger = logging.getLogger(__name__)


def chunk_id_to_uuid(chunk_id: str) -> str:
    """Point ID of a chunk; identical to the hybrid store's, so migrated points keep their IDs."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, chunk_id))


def collection_config() -> dict:
    """Arguments for create_collection: dense with int8 copies in RAM, sparse index on disk."""
    return {
        "vectors_config": {
            "dense": models.VectorParams(
                size=VECTOR_SIZE,
                distance=models.Distance.COSINE,
                quantization_config=models.ScalarQuantization(
                    scalar=models.ScalarQuantizationConfig(
                        type=models.ScalarType.INT8,
                        always_ram=True,
                    ),
                ),
            ),
        },
        "sparse_vectors_config": {
            "sparse": models.SparseVectorParams(
                index=models.SparseIndexParams(on_disk=True),
            ),
        },
    }


def ensure_collection(client: QdrantClient, name: str = COLLECTION) -> None:
    """Create the dense-sparse collection if it does not exist."""
    if client.collection_exists(name):
        return
    logger.info(f"Creating Qdrant collection '{name}' (dense + sparse)")
    client.create_collection(collection_name=name, **collection_config())


def _chunk_from_payload(payload: dict) -> Chunk:
    return Chunk(
        id=payload["chunk_id"],
        source_type=payload["source_type"],
        source_path=payload["source_path"],
        text=payload.get("text", ""),
        document_part_id=payload["document_part_id"],
        device_id=payload["device_id"],
        index=payload["index"],
        metadata=payload.get("metadata", {}),
        unit_locator=payload.get("unit_locator", ""),
    )


class QdrantVectorStoreDenseSparse(VectorStore):
    def __init__(self, client: QdrantClient, collection: str = COLLECTION):
        self.client = client
        self.collection = collection
        ensure_collection(client, collection)

    def add(self, chunk: Chunk, embedding: EmbeddingOutput) -> str:
        if not embedding.dense:
            raise ValueError("Dense embedding is required for the dense-sparse vector store.")
        if len(embedding.dense) != VECTOR_SIZE:
            raise ValueError(f"Vector size mismatch: expected {VECTOR_SIZE}, got {len(embedding.dense)}")
        if not embedding.sparse:
            raise ValueError("Sparse embedding is required for the dense-sparse vector store.")
        # embedding.colbert_vec is ignored: no per-token vectors are stored.
        point_id = chunk_id_to_uuid(chunk.id)
        self.client.upsert(
            collection_name=self.collection,
            points=[
                models.PointStruct(
                    id=point_id,
                    vector={
                        "dense": list(embedding.dense),
                        "sparse": to_qdrant_sparse(embedding.sparse),
                    },
                    payload={
                        "chunk_id": chunk.id,
                        "text": chunk.text,
                        "source_type": chunk.source_type,
                        "source_path": chunk.source_path,
                        "document_part_id": chunk.document_part_id,
                        "device_id": chunk.device_id,
                        "index": chunk.index,
                        "metadata": chunk.metadata,
                        "unit_locator": chunk.unit_locator,
                    },
                )
            ],
        )
        return point_id

    def search(
        self,
        query_embedding: EmbeddingOutput,
        top_k: int,
        prefetch_limit: Optional[int] = None,
        score_threshold: Optional[float] = None,
        dense_weight: float = DENSE_WEIGHT,
        sparse_weight: float = SPARSE_WEIGHT,
    ) -> List[Tuple[Chunk, float]]:
        if prefetch_limit is None:
            prefetch_limit = max(top_k * 3, 100)
        if not query_embedding.dense:
            raise ValueError("Dense embedding is required.")
        if not query_embedding.sparse:
            raise ValueError("Sparse embedding is required.")

        hits = self.client.query_points(
            collection_name=self.collection,
            prefetch=[
                models.Prefetch(
                    query=to_qdrant_sparse(query_embedding.sparse),
                    using="sparse",
                    limit=prefetch_limit,
                ),
                models.Prefetch(
                    query=list(query_embedding.dense),
                    using="dense",
                    limit=prefetch_limit,
                    # Exact search over the full-precision vectors: results do
                    # not depend on how the HNSW index was built, and at
                    # ~100k chunks it costs a few ms (SEARCH-001).
                    params=DENSE_SEARCH_PARAMS,
                ),
            ],
            # Weights follow the prefetch order: sparse, dense.
            query=models.RrfQuery(rrf=models.Rrf(weights=[sparse_weight, dense_weight])),
            with_payload=True,
            limit=top_k,
            score_threshold=score_threshold,
        )
        return [
            (_chunk_from_payload(hit.payload), hit.score if hit.score is not None else 0.0)
            for hit in hits.points
        ]

    def query(self, vector: EmbeddingOutput, top_k: int = 10, prefetch_limit=None) -> List[Tuple[Chunk, float]]:
        return self.search(vector, top_k, prefetch_limit)

    def clear(self) -> None:
        if os.environ.get("ALLOW_VECTOR_CLEAR", "false").lower() != "1":
            raise PermissionError("Clearing the vector store is not allowed.")
        self.client.delete_collection(self.collection)
        ensure_collection(self.client, self.collection)

    def delete_collection(self) -> None:
        if os.environ.get("ALLOW_VECTOR_CLEAR", "false").lower() != "1":
            raise PermissionError("Deleting the vector store collection is not allowed.")
        self.client.delete_collection(self.collection)

    def dimension(self) -> int:
        return VECTOR_SIZE

    def retrieve_chunk_by_id(self, chunk_id: str) -> Optional[Chunk]:
        result = self.client.retrieve(
            collection_name=self.collection,
            ids=[chunk_id_to_uuid(chunk_id)],
            with_payload=True,
        )
        if not result:
            logger.warning(f"Chunk with ID {chunk_id} not found in Qdrant collection '{self.collection}'")
            return None
        return _chunk_from_payload(result[0].payload)

    def count_chunks(self) -> int:
        return self.client.count(collection_name=self.collection, exact=True).count

    def remove_chunks(self, chunk_ids: List[str]) -> None:
        self.client.delete(
            collection_name=self.collection,
            points_selector=models.PointIdsList(points=[chunk_id_to_uuid(cid) for cid in chunk_ids]),
        )

    def export(self, file_path: str) -> io.BytesIO:
        raise NotImplementedError("Export is not supported for the dense-sparse store; use a Qdrant snapshot.")
