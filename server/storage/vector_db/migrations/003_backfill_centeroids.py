import logging
import numpy as np

logger = logging.getLogger(__name__)

BATCH_SIZE = 500

def run(conn, qdrant_client, collection_name: str):
    from collections import defaultdict
    from qdrant_client import models

    logger.info("Starting centroid migration...")

    # document_id -> [(point_id, dense_vector)]
    documents = defaultdict(list)

    offset = None

    while True:
        points, offset = qdrant_client.scroll(
            collection_name=collection_name,
            with_vectors=["dense"],
            with_payload=True,
            limit=BATCH_SIZE,
            offset=offset,
        )

        if not points:
            break

        for point in points:
            payload = point.payload or {}
            doc_id = payload.get("document_part_id")
            if doc_id is None:
                continue

            dense = point.vector["dense"]
            documents[doc_id].append((point.id, dense))

        if offset is None:
            break

    logger.info("Collected %d documents", len(documents))

    update_operations = []

    for doc_id, entries in documents.items():
        vectors = np.asarray([v for _, v in entries], dtype=np.float32)

        centroid = vectors.mean(axis=0)

        # optional: normalize if using cosine similarity
        norm = np.linalg.norm(centroid)
        if norm > 0:
            centroid /= norm

        centroid_list = centroid.tolist()

        for point_id, _ in entries:
            update_operations.append(
                models.SetPayloadOperation(
                    set_payload=models.SetPayload(
                        payload={
                            "centroid": centroid_list,
                        },
                        points=[point_id],
                    )
                )
            )

            if len(update_operations) >= 100:
                qdrant_client.batch_update_points(
                    collection_name=collection_name,
                    update_operations=update_operations,
                )
                update_operations.clear()

    if update_operations:
        qdrant_client.batch_update_points(
            collection_name=collection_name,
            update_operations=update_operations,
        )

    logger.info("Centroid migration complete.")

