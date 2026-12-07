import hashlib, json, signal, time
import redis
from opensearchpy import OpenSearch, helpers
from sentence_transformers import SentenceTransformer
from config import (OPENSEARCH_URL, REDIS_URL, WRITE_INDEX, EMBED_MODEL,
                    QUEUE, PROCESSING, DEAD_LETTER)
from chunking import chunk_markdown
from cache import invalidate_doc

# socket timeout must outlast the 5 s blocking pop below, or an idle worker crashes
r = redis.Redis.from_url(REDIS_URL, socket_timeout=30, health_check_interval=30)
search = OpenSearch(OPENSEARCH_URL, timeout=60, max_retries=5, retry_on_timeout=True)
model = SentenceTransformer(EMBED_MODEL)

running = True
def stop(*_):
    global running
    running = False            # finish the current job, then exit (KEDA scale-down)
signal.signal(signal.SIGTERM, stop)

def process(job):
    doc_id = job["doc_id"]
    new_hash = hashlib.sha256(job["text"].encode()).hexdigest()
    hash_key = f"doc_hash:{doc_id}"
    old_hash = r.get(hash_key)

    if old_hash and old_hash.decode() == new_hash:
        print(f"skip unchanged {doc_id}")
        return
    if old_hash:                # document changed: remove its old chunks and cached answers
        search.delete_by_query(index=WRITE_INDEX, conflicts="proceed",
                               body={"query": {"term": {"doc_id": doc_id}}})
        invalidate_doc(doc_id)

    chunks = chunk_markdown(job["text"], job["title"])
    if not chunks:
        return
    vectors = model.encode([c["text"] for c in chunks], batch_size=32,
                           normalize_embeddings=True)

    actions = [
        {
            "_index": WRITE_INDEX,
            "_id": f"{doc_id}#{i}",          # same chunk -> same id, so retries overwrite
            "_source": {
                "doc_id": doc_id, "chunk_no": i, "title": job["title"],
                "section": c["section"], "text": c["text"],
                "allowed_groups": job["allowed_groups"],
                "embedding": vec.tolist(),
            },
        }
        for i, (c, vec) in enumerate(zip(chunks, vectors))
    ]
    helpers.bulk(search, actions, chunk_size=500, max_retries=5)
    r.set(hash_key, new_hash)
    print(f"indexed {doc_id}: {len(actions)} chunks")

while running:
    try:
        raw = r.blmove(QUEUE, PROCESSING, timeout=5, src="RIGHT", dest="LEFT")
    except (redis.ConnectionError, redis.TimeoutError) as exc:   # Redis restarting: wait, retry
        print(f"redis unavailable, retrying: {exc}")
        time.sleep(2)
        continue
    if raw is None:
        continue
    try:
        process(json.loads(raw))
    except Exception as exc:
        print(f"failed, sent to dead letter: {exc}")
        r.lpush(DEAD_LETTER, raw)
    finally:
        r.lrem(PROCESSING, 1, raw)