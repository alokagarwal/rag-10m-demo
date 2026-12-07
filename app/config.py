import os

OPENSEARCH_URL = os.getenv("OPENSEARCH_URL", "http://localhost:9200")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

INDEX_ALIAS = os.getenv("INDEX_ALIAS", "docs")
# During a re-index, point writers at the new index (e.g. docs-v2) before switching the alias.
WRITE_INDEX = os.getenv("WRITE_INDEX", INDEX_ALIAS)

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
EMBED_DIM = 384
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.getenv("LLM_MODEL", "llama3.2")

QUEUE = "ingest:queue"
PROCESSING = "ingest:processing"
DEAD_LETTER = "ingest:dead"