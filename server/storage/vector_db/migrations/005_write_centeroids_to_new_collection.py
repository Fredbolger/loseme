import logging
from collections import defaultdict

import numpy as np

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def run(conn, qdrant_client, chunk_collection: str):
    from qdrant_client import models

    logger.info("Starting centroid creation migration...")

    centroid_collection = "centroids"

    # document_part_id -> [(vector, payload)]
    documents = defaultdict(list)

    offset = None

    while True:
        points, offset = qdrant_client.scroll(
            collection_name=chunk_collection,
            with_vectors=["dense"],
            with_payload=True,
            limit=BATCH_SIZE,
            offset=offset,
        )

        if not points:
            break

        for point in points:
            payload = point.payload or {}
            document_id = payload.get("document_part_id")
            if document_id is None:
                continue

            documents[document_id].append(
                (
                    np.asarray(point.vector["dense"], dtype=np.float32),
                    payload,
                )
            )

        if offset is None:
            break

    logger.info("Found %d documents", len(documents))

    upserts = []

    for document_id, entries in documents.items():
        vectors = np.stack([v for v, _ in entries])

        centroid = vectors.mean(axis=0)

        # normalize for cosine collections
        norm = np.linalg.norm(centroid)
        if norm > 0:
            centroid /= norm

        # reuse payload from first chunk
        payload = dict(entries[0][1])

        # optional cleanup
        payload.pop("chunk_index", None)
        payload.pop("chunk_text", None)
        payload.pop("text", None)

        payload["chunk_count"] = len(entries)

        upserts.append(
            models.PointStruct(
                id=document_id,            # UUID string
                vector={
                    "dense": centroid.tolist(),
                },
                payload=payload,
            )
        )

        if len(upserts) >= 100:
            qdrant_client.upsert(
                collection_name=centroid_collection,
                wait=True,
                points=upserts,
            )
            logger.info("Upserted %d centroids...", len(upserts))
            upserts.clear()

    if upserts:
        qdrant_client.upsert(
            collection_name=centroid_collection,
            wait=True,
            points=upserts,
        )

    logger.info(
        "Migration complete. Created %d centroid points.",
        len(documents),
    )

