FROM python:3.11-slim AS loseme-server

WORKDIR /app

RUN apt-get update && \
    apt-get install -y build-essential zlib1g-dev && \
    rm -rf /var/lib/apt/lists/*

COPY core/ /core/
RUN pip install --no-cache-dir /core

# CPU build of PyTorch only: the server embeds search queries, documents are
# embedded by the GPU worker (SEARCH-006, RUNS-003). Nothing imports
# torchvision or torchaudio; a mismatched torchvision broke importing
# sentence_transformers.
RUN pip install --no-cache-dir torch \
    --index-url https://download.pytorch.org/whl/cpu

RUN pip install --no-cache-dir matplotlib

COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server/pyproject.toml .

COPY server/api/      api/
COPY server/pipeline/ pipeline/
COPY server/storage/  storage/
COPY server/preview/  preview/
COPY server/wiring.py wiring.py
COPY server/scripts/  scripts/
COPY server/paperless_api_client.py paperless_api_client.py
COPY server/paperless_ingestion.py paperless_ingestion.py
COPY server/ingestion_sources.py ingestion_sources.py


RUN pip install --no-cache-dir --no-deps .

ENV PYTHONPATH=/app

# Version stamp (VER-001): the root VERSION and the commit the image was
# built from (build argument; "unknown" when not given). Last, so a new
# commit rebuilds only this layer.
COPY VERSION /app/VERSION
ARG LOSEME_COMMIT=unknown
ENV LOSEME_VERSION_FILE=/app/VERSION LOSEME_COMMIT=${LOSEME_COMMIT}

EXPOSE 8000

CMD ["uvicorn", "api.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
