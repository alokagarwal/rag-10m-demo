import contextlib, functools, hashlib, json, sys, time
import redis, requests
from opensearchpy import OpenSearch
from config import (OPENSEARCH_URL, REDIS_URL, INDEX_ALIAS, EMBED_MODEL, EMBED_DIM,
                    RERANK_MODEL, OLLAMA_URL, LLM_MODEL)
from cache import exact_lookup, semantic_lookup, store, ensure_index
from citations import extract_citations

r = redis.Redis.from_url(REDIS_URL)
search = OpenSearch(OPENSEARCH_URL)


# Models load on first use, not at import: an exact cache hit never needs them,
# and loading torch + both models takes several seconds on a laptop CPU.
@functools.cache
def get_embedder():
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(EMBED_MODEL)


@functools.cache
def get_reranker():
    from sentence_transformers import CrossEncoder
    return CrossEncoder(RERANK_MODEL)


def embed(text):
    return get_embedder().encode(text, normalize_embeddings=True).tolist()

# Demo users and their groups. In production these come from your identity provider.
USERS = {
    "alok": ["everyone"],
    "hana": ["everyone", "hr"],
}
NOT_FOUND = "I couldn't find that in the documents I can access."


def llm(prompt, json_mode=False):
    body = {"model": LLM_MODEL, "prompt": prompt, "stream": False,
            "options": {"temperature": 0}}
    if json_mode:
        body["format"] = "json"
    resp = requests.post(f"{OLLAMA_URL}/api/generate", json=body, timeout=120)
    resp.raise_for_status()
    return resp.json()["response"].strip()


def cache_key(prefix, text):
    normalised = " ".join(text.lower().split())
    return f"{prefix}:{hashlib.sha256(normalised.encode()).hexdigest()}"


# Step 1: query rewrite, cached so repeat questions skip the LLM call
def rewrite(question):
    key = cache_key("rewrite", question)
    if (hit := r.get(key)):
        return hit.decode()
    query = llm("Rewrite this question as a clear, standalone search query. "
                "Expand any acronyms. Return only the query.\n\nQuestion: " + question)
    r.set(key, query, ex=86_400)
    return query


# Optional HyDE: embed a fake answer instead of the question, cached
def hyde_vector(query):
    key = cache_key("hyde", query)
    if (hit := r.get(key)):
        return json.loads(hit)
    fake_answer = llm("Write a short paragraph from a company document that answers: " + query)
    vector = embed(fake_answer)
    r.set(key, json.dumps(vector), ex=86_400)
    return vector


# Steps 2 and 3: permission filter applied INSIDE both searches
def keyword_search(query, groups, k=100):
    body = {
        "size": k,
        "_source": {"excludes": ["embedding"]},
        "query": {"bool": {
            "must": {"multi_match": {"query": query,
                                      "fields": ["title^2", "section^2", "text"]}},
            "filter": {"terms": {"allowed_groups": groups}},
        }},
    }
    return search.search(index=INDEX_ALIAS, body=body)["hits"]["hits"]


def vector_search(vector, groups, k=100):
    body = {
        "size": k,
        "_source": {"excludes": ["embedding"]},
        "query": {"knn": {"embedding": {
            "vector": vector,
            "k": k,
            "filter": {"terms": {"allowed_groups": groups}},
        }}},
    }
    return search.search(index=INDEX_ALIAS, body=body)["hits"]["hits"]


def reciprocal_rank_fusion(*result_lists, k=60):
    """Score = sum of 1 / (k + rank) across lists. Uses positions, not raw scores."""
    scores, sources = {}, {}
    for results in result_lists:
        for rank, hit in enumerate(results, start=1):
            scores[hit["_id"]] = scores.get(hit["_id"], 0.0) + 1.0 / (k + rank)
            sources[hit["_id"]] = hit["_source"]
    ranked = sorted(scores, key=scores.get, reverse=True)
    return [{**sources[i], "id": i, "rrf_score": scores[i]} for i in ranked]


# Step 4: cross-encoder rerank of the top fused candidates
def rerank(query, candidates, pool=50, top_n=5):
    pool_items = candidates[:pool]
    if not pool_items:
        return []
    scores = get_reranker().predict([(query, c["text"]) for c in pool_items])
    for c, s in zip(pool_items, scores):
        c["rerank_score"] = float(s)
    return sorted(pool_items, key=lambda c: c["rerank_score"], reverse=True)[:top_n]


# Step 5: grounded generation with citations
def generate(question, chunks):
    context = "\n\n".join(
        f"[{i}] ({c['title']} > {c['section']})\n{c['text']}"
        for i, c in enumerate(chunks, start=1)
    )
    prompt = f"""Answer the question using ONLY the documents below.
After each fact, cite the document number in brackets, like [1].
If the answer is not in the documents, reply exactly: {NOT_FOUND}

Documents:
{context}

Question: {question}
Answer:"""
    return llm(prompt)


def _answer(question, groups, use_hyde=False, min_score=0.1, timings=None):
    t = Timer(timings)
    with t("load embedder"):            # no-ops if already loaded in this process
        get_embedder()
    with t("load reranker"):            # every `make ask` is a new process, so this runs each time
        get_reranker()
    with t("rewrite (LLM)"):
        query = rewrite(question)
    with t("embed query"):
        vector = hyde_vector(query) if use_hyde else embed(query)
    with t("search (BM25 + vector)"):
        keyword, semantic = keyword_search(query, groups), vector_search(vector, groups)
    with t("merge (RRF)"):
        fused = reciprocal_rank_fusion(keyword, semantic)
    with t("rerank (cross-encoder)"):
        top = rerank(query, fused)
    if not top or top[0]["rerank_score"] < min_score:   # weak evidence: don't guess
        return {"answer": NOT_FOUND, "query": query, "chunks": [],
                "sources": [], "invalid_citations": []}
    with t("generate (LLM)"):
        answer = generate(question, top)
    sources, invalid = extract_citations(answer, top)
    return {"answer": answer, "query": query, "chunks": top,
            "sources": sources, "invalid_citations": invalid}


class Timer:
    """Records each step's wall-clock seconds in a dict: with t("rerank"): ..."""
    def __init__(self, timings):
        self.timings = timings if timings is not None else {}

    @contextlib.contextmanager
    def __call__(self, step):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.timings[step] = self.timings.get(step, 0.0) + time.perf_counter() - started


ensure_index(EMBED_DIM)


def ask(question, user, use_hyde=False, min_score=0.1, use_cache=True, shadow=False, timings=None):
    groups = USERS[user]
    t = Timer(timings)
    q_vector = None

    cached, kind, similarity, matched = (None, "off", 0.0, None)
    if use_cache:
        with t("cache: exact (Redis)"):
            cached = exact_lookup(question, groups)
        if cached:
            kind, similarity, matched = "exact", 1.0, question
        else:
            with t("load embedder"):
                get_embedder()
            with t("embed question"):
                q_vector = embed(question)
            with t("cache: semantic (OpenSearch)"):
                cached, similarity, matched = semantic_lookup(q_vector, groups)
            kind = "semantic" if cached else "miss"
        if cached and not shadow:
            return {**cached, "cache": kind, "similarity": round(similarity, 3)}

    result = _answer(question, groups, use_hyde, min_score, t.timings)

    if cached and shadow and kind == "semantic":
        r.lpush("cache:shadow", json.dumps({
            "question": question, "cached_question": matched,
            "cached_answer": cached["answer"], "fresh_answer": result["answer"],
            "similarity": similarity,
        }))
    if use_cache and result["chunks"]:        # never cache not-found answers
        with t("save to cache"):
            store(question, q_vector or embed(question), groups, result)
    return {**result, "cache": kind, "similarity": round(similarity, 3)}


if __name__ == "__main__":
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    words = [a for a in sys.argv[1:] if not a.startswith("--")]
    user, question = words[0], " ".join(words[1:])
    started, timings = time.perf_counter(), {}
    result = ask(question, user, timings=timings, use_hyde="--hyde" in flags,
                 use_cache="--no-cache" not in flags, shadow="--shadow" in flags)
    print(f"\nuser: {user} {USERS[user]}   cache: {result['cache']}   "
          f"time: {time.perf_counter() - started:.1f}s")
    print(f"rewritten: {result['query']}\n")
    print(result["answer"], "\n")
    for i, c in enumerate(result["chunks"], start=1):
        print(f"  [{i}] {c['doc_id']} > {c['section']}  rerank={c['rerank_score']:.2f}")
    if result.get("invalid_citations"):
        print(f"  invalid citation markers: {result['invalid_citations']}")
    total = time.perf_counter() - started
    print("\n  time per step:")
    for step, secs in timings.items():
        print(f"    {step:<30}{secs:6.1f}s  {'#' * round(secs / total * 30)}")
    print(f"    {'total':<30}{total:6.1f}s")
