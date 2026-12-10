FROM python:3.11-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.5 /uv /usr/local/bin/uv

WORKDIR /app
# print straight to the pod log, no buffering
ENV PYTHONUNBUFFERED=1

# CPU-only torch keeps the image small; the worker image is Linux, so the Intel-Mac pins don't apply here
RUN uv pip install --system --no-cache torch --index-url https://download.pytorch.org/whl/cpu \
 && uv pip install --system --no-cache sentence-transformers opensearch-py redis requests

RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"

COPY app/ .

CMD ["python", "worker.py"]
