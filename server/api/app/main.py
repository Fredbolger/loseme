from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import logging
import sys
 
from api.app.routes import (
    ingest_router, health_router, search_router, document_router,
    chunk_router, runs_router, sources_router, queue_router, database_router, llm_router, paperless_router, ml_labels_router,
    embedding_router,
)
from api.app.core.auth import APIKeyMiddleware
from contextlib import asynccontextmanager
from storage.metadata_db.db import init_db
from storage.metadata_db.search_sessions import init_search_history_schema


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup actions
    logger.info("Starting up the API...")
    init_db()
    init_search_history_schema()
    yield
    # Shutdown actions
    logger.info("Shutting down the API...")

app = FastAPI(
        title="Local Semantic Memory API",
        lifespan=lifespan
    )
# Setup logging
logging.basicConfig(
    level=logging.DEBUG,
    stream=sys.stdout,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("api")  # Any name
# mute httpx logger
logging.getLogger("httpx").setLevel(logging.WARNING)

# ── Middleware (order matters — auth before CORS) ─────────────
app.add_middleware(APIKeyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*", "X-API-Key"],
)


app.include_router(ingest_router)
app.include_router(health_router)
app.include_router(search_router)
app.include_router(document_router)
app.include_router(chunk_router)
app.include_router(runs_router)
app.include_router(sources_router)
app.include_router(queue_router)
app.include_router(database_router)
app.include_router(llm_router)
app.include_router(paperless_router)
app.include_router(ml_labels_router)
app.include_router(embedding_router)
    
logger.info("API initialized with routers.")

@app.get("/")
def root():
    return {"status": "ok"}
