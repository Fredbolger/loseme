from loseme_core.config import CHUNKER_TYPE, EMBEDDING_MODEL, VECTOR_STORAGE 

import functools
import logging
logger = logging.getLogger(__name__)

def build_chunker():
    if CHUNKER_TYPE == "semantic":
        from pipeline.chunking.semantic_chunker import SemanticChunker
        return SemanticChunker(embedder=build_embedding_provider())

    elif CHUNKER_TYPE == "sentence":
        from pipeline.chunking.sentence_chunker import SentenceAwareChunker
        return SentenceAwareChunker()

    elif CHUNKER_TYPE == "simple":
        from pipeline.chunking.simple_chunker import SimpleTextChunker
        return SimpleTextChunker()

    raise ValueError(f"Unknown chunker type {CHUNKER_TYPE}")

@functools.cache
def build_embedding_provider():
    """Return the process-wide embedding provider, built on first use.

    Cached because each provider loads the model (BGE-M3: about 0.9 s and
    2 GB); every caller shares one instance.
    """
    if EMBEDDING_MODEL.startswith("sentence-transformer:"):
        from pipeline.embeddings.sentence_transformer import SentenceTransformerEmbeddingProvider
        logger.info(f"Using SentenceTransformer embedding model: {EMBEDDING_MODEL}")
        model = EMBEDDING_MODEL.split(":", 1)[1]
        return SentenceTransformerEmbeddingProvider(model)
    elif EMBEDDING_MODEL == "nomic-ai/nomic-embed-text-v1":
        from pipeline.embeddings.nomic import NomicEmbeddingProvider
        logger.info(f"Using Nomic embedding model: {EMBEDDING_MODEL}")
        return NomicEmbeddingProvider()
    elif EMBEDDING_MODEL == "bge-m3":
        from pipeline.embeddings.bgem3 import BGEM3EmbeddingProvider
        logger.info(f"Using BGEM3 embedding model: {EMBEDDING_MODEL}")
        return BGEM3EmbeddingProvider()

    raise ValueError(f"Unknown embedding model {EMBEDDING_MODEL}")

def vector_collection_name() -> str:
    """Qdrant collection of the configured storage mode (SEARCH-003)."""
    if VECTOR_STORAGE == "qdrant-dense-sparse":
        from storage.vector_db.qdrant_store_dense_sparse import COLLECTION
        return COLLECTION
    return "chunks"


def build_vector_store(client):
    if VECTOR_STORAGE == "in-memory":
        from storage.vector_db.in_memory import InMemoryVectorStore
        return InMemoryVectorStore(client)
    elif VECTOR_STORAGE == "qdrant":
        from storage.vector_db.qdrant_store import QdrantVectorStore
        return QdrantVectorStore(client)
    elif VECTOR_STORAGE == "qdrant-hybrid":
        # Hybrid storage only makes sense with a hybrid embedding model
        if EMBEDDING_MODEL not in ["bge-m3"]: 
            raise ValueError("Qdrant hybrid storage requires 'hybrid' embedding model")
        from storage.vector_db.qdrant_store_hybrid import QdrantVectorStoreHybrid
        return  QdrantVectorStoreHybrid(client)
    elif VECTOR_STORAGE == "qdrant-dense-sparse":
        # Dense + sparse vectors need BGE-M3 as well (SEARCH-001)
        if EMBEDDING_MODEL not in ["bge-m3"]:
            raise ValueError("Qdrant dense-sparse storage requires the 'bge-m3' embedding model")
        from storage.vector_db.qdrant_store_dense_sparse import QdrantVectorStoreDenseSparse
        return QdrantVectorStoreDenseSparse(client)

    raise ValueError(f"Unknown vector storage type {VECTOR_STORAGE}")
