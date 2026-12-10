import hashlib, json, time
import redis
from opensearchpy import OpenSearch
from config import OPENSEARCH_URL, REDIS_URL

CACHE_INDEX = "answer-cache"
PROMPT_VERSION = "v1"     # bump when the prompt changes: old entries stop matching
SIMILARITY = 0.95          # cosine threshold; tune on labelled question pairs
TTL_SECONDS = 86_400

r = redis.Redis.from_url(REDIS_URL)
search = OpenSearch(OPENSEARCH_URL)


def groups_key(groups):
    return ",".join(sorted(groups))


def ensure_index(dim):
    if search.indices.exists(index=CACHE_INDEX):
        return
    search.indices.create(index=CACHE_INDEX, body={
        "settings": {"index": {"knn": True}},
        "mappings": {"properties": {
            "question": {"type": "text"},
            "result": {"type": "object", "enabled": False},   # stored, not indexed
            "doc_ids": {"type": "keyword"},                     # for invalidation
            "groups_key": {"type": "keyword"},
            "prompt_version": {"type": "keyword"},
            "created_at": {"type": "date", "format": "epoch_second"},
            "embedding": {"type": "knn_vector", "dimension": dim,
                          "method": {"name": "hnsw", "engine": "lucene",
                                     "space_type": "cosinesimil"}},
        }},
    })


def _exact_key(question, groups):
    normalised = " ".join(question.lower().split())
    raw = f"{PROMPT_VERSION}|{groups_key(groups)}|{normalised}"
    return "answer:" + hashlib.sha256(raw.encode()).hexdigest()


def exact_lookup(question, groups):
    """Redis, keyed by the normalised question + groups. No embedding needed."""
    hit = r.get(_exact_key(question, groups))
    if hit:
        r.incr("cache:exact_hit")
        return json.loads(hit)
    return None


def semantic_lookup(vector, groups, info=None):
    """OpenSearch k-NN over earlier questions from the same groups. Returns (result, cosine, question).
    If `info` is a dict, the closest earlier question and its cosine go in it, hit or miss (for the trace)."""
    body = {
        "size": 1,
        "_source": ["question", "result"],
        "query": {"knn": {"embedding": {
            "vector": vector, "k": 1,
            "filter": {"bool": {"filter": [
                {"term": {"groups_key": groups_key(groups)}},
                {"term": {"prompt_version": PROMPT_VERSION}},
                {"range": {"created_at": {"gte": int(time.time()) - TTL_SECONDS}}},
            ]}},
        }}},
    }
    hits = search.search(index=CACHE_INDEX, body=body)["hits"]["hits"]
    if hits:
        cosine = 2 * hits[0]["_score"] - 1      # lucene cosinesimil score = (1 + cos) / 2
        if info is not None:
            info.update(closest=hits[0]["_source"]["question"], cosine=cosine, threshold=SIMILARITY)
        if cosine >= SIMILARITY:
            r.incr("cache:semantic_hit")
            src = hits[0]["_source"]
            return src["result"], cosine, src["question"]
    r.incr("cache:miss")
    return None, 0.0, None


def lookup(question, vector, groups):
    """Both caches in order. Returns (result, kind, similarity, matched_question).
    `vector` may be a function: it is only called if the exact lookup misses."""
    hit = exact_lookup(question, groups)
    if hit:
        return hit, "exact", 1.0, question
    result, cosine, matched = semantic_lookup(vector() if callable(vector) else vector, groups)
    return (result, "semantic", cosine, matched) if result else (None, "miss", 0.0, None)


def store(question, vector, groups, result):
    r.set(_exact_key(question, groups), json.dumps(result), ex=TTL_SECONDS)
    search.index(index=CACHE_INDEX, body={
        "question": question,
        "result": result,
        "doc_ids": sorted({c["doc_id"] for c in result["chunks"]}),
        "groups_key": groups_key(groups),
        "prompt_version": PROMPT_VERSION,
        "created_at": int(time.time()),
        "embedding": vector,
    })


def invalidate_doc(doc_id):
    """Drop cached answers built from a document that has changed."""
    if search.indices.exists(index=CACHE_INDEX):
        search.delete_by_query(index=CACHE_INDEX, conflicts="proceed",
                               body={"query": {"term": {"doc_ids": doc_id}}})


def stats():
    exact, semantic, miss = (int(r.get(k) or 0) for k in
                             ("cache:exact_hit", "cache:semantic_hit", "cache:miss"))
    total = (exact + semantic + miss) or 1
    return {"requests": exact + semantic + miss,
            "exact_hit_rate": round(exact / total, 3),
            "semantic_hit_rate": round(semantic / total, 3),
            "miss_rate": round(miss / total, 3)}