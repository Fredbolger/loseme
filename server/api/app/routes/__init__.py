from .ingest import router as ingest_router
from .health import router as health_router
from .search import router as search_router
from .documents import router as document_router
from .chunks import router as chunk_router
from .runs import router as runs_router
from .sources import router as sources_router
from .queue import router as queue_router
from .database import router as database_router
from .llm import router as llm_router
from .paperless import router as paperless_router
from .ml_labels import router as ml_labels_router
from .embedding import router as embedding_router

__all__ = ["ingest_router", "health_router", "search_router", "document_router", "chunk_router", "runs_router", "sources_router", "queue_router", "database_router", "llm_router", "paperless_router", "ml_labels_router", "embedding_router"]
