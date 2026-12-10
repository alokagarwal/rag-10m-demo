import os

OPENSEARCH_URL = os.getenv("OPENSEARCH_URL", "http://localhost:9200")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

INDEX_ALIAS = os.getenv("INDEX_ALIAS", "docs")
# During a re-index, point writers at the new index (e.g. docs-v2) before switching the alias.
WRITE_INDEX = os.getenv("WRITE_INDEX", INDEX_ALIAS)

EMBED_MODEL = os.getenv("EMBED_MODEL", "BAAI/bge-small-en-v1.5")
EMBED_DIM = 384
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")
# The cross-encoder is the heaviest CPU step: it reads every (question, chunk) pair in full.
# Wikipedia chunks are long, so score fewer candidates and cut each pair at 256 tokens.
RERANK_POOL = int(os.getenv("RERANK_POOL", "20"))
RERANK_MAX_LENGTH = int(os.getenv("RERANK_MAX_LENGTH", "256"))
# How many reranked chunks go to the LLM. Each Wikipedia chunk is ~500 tokens, and a laptop CPU
# reads the prompt at roughly 20 tokens/s, so 3 chunks instead of 5 saves ~40 s per answer.
TOP_N = int(os.getenv("TOP_N", "3"))
# Leave CPU for Ollama, Docker and the Mac itself: torch takes every core by default.
TORCH_THREADS = int(os.getenv("TORCH_THREADS", "4"))

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
LLM_MODEL = os.getenv("LLM_MODEL", "llama3.2")

QUEUE = "ingest:queue"
PROCESSING = "ingest:processing"
DEAD_LETTER = "ingest:dead"