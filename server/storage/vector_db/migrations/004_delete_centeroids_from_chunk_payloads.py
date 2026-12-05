import logging

logger = logging.getLogger(__name__)

BATCH_SIZE = 500


def run(conn, qdrant_client, collection_name: str):
    from qdrant_client import models

    logger.info("Starting centroid payload cleanup...")

    scroll_filter = models.Filter(
        must=[
            models.FieldCondition(
                key="centroid",
                range=models.Range(
                    gte=float("-inf"),
                ),
            )
        ]
    )

    offset = None
    total_updated = 0

    while True:
        points, offset = qdrant_client.scroll(
            collection_name=collection_name,
            scroll_filter=scroll_filter,
            with_payload=False,
            limit=BATCH_SIZE,
            offset=offset,
        )

        if not points:
            break

        update_operations = [
            models.DeletePayloadOperation(
                delete_payload=models.DeletePayload(
                    keys=["centroid"],
                    points=[point.id],
                )
            )
            for point in points
        ]

        qdrant_client.batch_update_points(
            collection_name=collection_name,
            update_operations=update_operations,
        )

        total_updated += len(update_operations)
        logger.info("Removed centroid from %d points...", total_updated)

        if offset is None:
            break

    logger.info("Cleanup complete. Updated %d points.", total_updated)

