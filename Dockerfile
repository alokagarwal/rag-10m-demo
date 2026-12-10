# syntax=docker/dockerfile:1.7
# One Dockerfile, two images:
#   docker build --target worker -t rag-worker:dev .   (ingestion worker)
#   docker build --target api    -t rag-api:dev .      (query API, reranker added)
# The shared "base" stage is built once and reused by both.

FROM python:3.11-slim AS base
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv
WORKDIR /app
# models live in the image under /models; uv copies from its cache instead of hard-linking
ENV HF_HOME=/models UV_LINK_MODE=copy

# Python packages: kept in a Docker build cache that survives rebuilds,
# so torch and the rest download once and are reused even when this step reruns.
# CPU-only torch keeps the image small; the image is Linux, so the Intel-Mac pins don't apply here
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --system torch --index-url https://download.pytorch.org/whl/cpu \
 && uv pip install --system sentence-transformers opensearch-py redis requests fastapi "uvicorn[standard]"

# Embedder: downloaded into a build cache once, then copied into the image
RUN --mount=type=cache,target=/hf-cache \
    HF_HOME=/hf-cache python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')" \
 && mkdir -p /models/hub \
 && cp -r /hf-cache/hub/models--BAAI--bge-small-en-v1.5 /models/hub/


# ---- ingestion worker -------------------------------------------------------
FROM base AS worker
# print straight to the pod log, no buffering
ENV PYTHONUNBUFFERED=1
COPY app/ .
CMD ["python", "worker.py"]


# ---- query API: FastAPI + both models built in, so pods start without downloading
FROM base AS api
RUN --mount=type=cache,target=/hf-cache \
    HF_HOME=/hf-cache python -c "from sentence_transformers import CrossEncoder; CrossEncoder('BAAI/bge-reranker-base')" \
 && cp -r /hf-cache/hub/models--BAAI--bge-reranker-base /models/hub/
# print straight to the pod log, no buffering
ENV PYTHONUNBUFFERED=1
COPY app/ .
EXPOSE 8000
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
