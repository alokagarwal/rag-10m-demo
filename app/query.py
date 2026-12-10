import contextlib, functools, hashlib, json, os, sys, time
import redis, requests
from opensearchpy import OpenSearch
from config import (OPENSEARCH_URL, REDIS_URL, INDEX_ALIAS, EMBED_MODEL, EMBED_DIM,
                    RERANK_MODEL, OLLAMA_URL, LLM_MODEL,
                    RERANK_POOL, RERANK_MAX_LENGTH, TORCH_THREADS, TOP_N)
from cache import exact_lookup, semantic_lookup, store, ensure_index
from citations import extract_citations

r = redis.Redis.from_url(REDIS_URL)
search = OpenSearch(OPENSEARCH_URL)


# Models load on first use, not at import: an exact cache hit never needs them,
# and loading torch + both models takes several seconds on a laptop CPU.
def _limit_threads():
    import torch
    torch.set_num_threads(TORCH_THREADS)


@functools.cache
def get_embedder():
    _limit_threads()
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(EMBED_MODEL)


@functools.cache
def get_reranker():
    _limit_threads()
    from sentence_transformers import CrossEncoder
    return CrossEncoder(RERANK_MODEL, max_length=RERANK_MAX_LENGTH)


def embed(text):
    return get_embedder().encode(text, normalize_embeddings=True).tolist()

# Demo users and their groups. In production these come from your identity provider.
USERS = {
    "alok": ["everyone"],
    "hana": ["everyone", "hr"],
}
NOT_FOUND = "I couldn't find that in the documents I can access."


def llm(prompt, json_mode=False, stats=None):
    body = {"model": LLM_MODEL, "prompt": prompt, "stream": False,
            "options": {"temperature": 0}}
    if json_mode:
        body["format"] = "json"
    resp = requests.post(f"{OLLAMA_URL}/api/generate", json=body, timeout=120)
    resp.raise_for_status()
    data = resp.json()
    if stats is not None:                 # Ollama reports token counts with every reply
        stats.update(tokens_in=data.get("prompt_eval_count", 0), tokens_out=data.get("eval_count", 0))
    return data["response"].strip()


def cache_key(prefix, text):
    normalised = " ".join(text.lower().split())
    return f"{prefix}:{hashlib.sha256(normalised.encode()).hexdigest()}"


# Step 1: query rewrite, cached so repeat questions skip the LLM call
def rewrite(question, info=None):
    info = info if info is not None else {}
    key = cache_key("rewrite", question)
    if (hit := r.get(key)):
        info["cached"] = True
        return hit.decode()
    info["cached"] = False
    query = llm("Rewrite this question as a clear, standalone search query. "
                "Expand any acronyms. Return only the query.\n\nQuestion: " + question, stats=info)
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
def rerank(query, candidates, pool=RERANK_POOL, top_n=TOP_N):
    pool_items = candidates[:pool]
    if not pool_items:
        return []
    scores = get_reranker().predict([(query, c["text"]) for c in pool_items])
    for c, s in zip(pool_items, scores):
        c["rerank_score"] = float(s)
    return sorted(pool_items, key=lambda c: c["rerank_score"], reverse=True)[:top_n]


# Step 5: grounded generation with citations
def generate(question, chunks, stats=None):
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
If you answer, use one or two sentences and put the document number in brackets after each fact, like [1].
Answer:"""
    return llm(prompt, stats=stats)


def _answer(question, groups, use_hyde=False, min_score=0.1, timings=None, trace=None):
    trace = trace or Trace(enabled=False)
    t = Timer(timings)
    with t("load embedder"):            # no-ops if already loaded in this process
        get_embedder()
    with t("load reranker"):            # every `make ask` is a new process, so this runs each time
        get_reranker()

    info = {}
    with t("rewrite (LLM)"):
        query = rewrite(question, info)
    how = "from the rewrite cache" if info["cached"] else \
        f"LLM {LLM_MODEL}, {t.timings['rewrite (LLM)']:.1f}s"
    trace("rewrite", f'"{_short(query, 70)}"  ({how})')
    trace("rewrite", f"permission filter for both searches: allowed_groups in {groups}")

    with t("embed query"):
        vector = hyde_vector(query) if use_hyde else embed(query)
    with t("search (BM25 + vector)"):
        keyword, semantic = keyword_search(query, groups), vector_search(vector, groups)
    for name, hits in (("BM25  ", keyword), ("vector", semantic)):
        top = f'top {hits[0]["_source"]["doc_id"]} "{_short(hits[0]["_source"]["title"], 35)}"' if hits else "no hits"
        trace("search", f"{name} {len(hits):>3} chunks the user may see, {top}")
    with t("merge (RRF)"):
        fused = reciprocal_rank_fusion(keyword, semantic)
    both = len({h["_id"] for h in keyword} & {h["_id"] for h in semantic})
    trace("search", f"RRF    {len(fused):>3} unique chunks ({both} found by both); "
                    f"sending the top {min(RERANK_POOL, len(fused))} to the reranker")

    with t("rerank (cross-encoder)"):
        top = rerank(query, fused)
    trace("rerank", f"scored {min(RERANK_POOL, len(fused))} pairs in {t.timings['rerank (cross-encoder)']:.1f}s, kept {len(top)}:")
    for i, c in enumerate(top, start=1):
        trace("rerank", f"  [{i}] {c['rerank_score']:5.2f}  {_label(c)}")
    if not top or top[0]["rerank_score"] < min_score:   # weak evidence: don't guess
        best = top[0]["rerank_score"] if top else 0.0
        trace("rerank", f"best {best:.2f} < min_score {min_score} → refuse here, no LLM call")
        return {"answer": NOT_FOUND, "query": query, "chunks": [],
                "sources": [], "invalid_citations": []}
    trace("rerank", f"best {top[0]['rerank_score']:.2f} ≥ min_score {min_score} → generate")

    stats = {}
    trace("generate", f"{LLM_MODEL}: question + {len(top)} chunks, waiting for the answer…")
    with t("generate (LLM)"):
        answer = generate(question, top, stats)
    sources, invalid = extract_citations(answer, top)
    secs = t.timings["generate (LLM)"]
    trace("generate", f"{stats.get('tokens_in', '?')} tokens in, {stats.get('tokens_out', '?')} out, {secs:.1f}s"
                      f" · cites {['[%d] %s' % (c['marker'], c['doc_id']) for c in sources] or 'nothing'}"
                      + (f" · invalid markers {invalid}" if invalid else ""))
    if answer.strip() == NOT_FOUND:
        trace("generate", "the LLM read the chunks and found no answer in them")
    return {"answer": answer, "query": query, "chunks": top,
            "sources": sources, "invalid_citations": invalid}


class Trace:
    """Prints the question's journey through the boxes on the architecture slide, live.
    One Trace per question, so API requests running side by side don't mix their lines.
    Off with TRACE=0."""
    BOXES = {"user": "① User", "gateway": "② Gateway", "rewrite": "③ Rewrite",
             "search": "④ Search", "rerank": "⑤ Rerank", "generate": "⑥ Generate"}

    def __init__(self, enabled=None, tag=""):
        self.enabled = os.getenv("TRACE", "1") != "0" if enabled is None else enabled
        self.started = time.perf_counter()
        self.tag = tag

    def __call__(self, box, message):
        if self.enabled:
            elapsed = time.perf_counter() - self.started
            print(f"[{elapsed:6.1f}s]{self.tag} {self.BOXES[box]:<11} {message}", flush=True)


def _short(text, n=60):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def _label(c):
    return f'{c["doc_id"]} "{_short(c["title"], 30)} > {_short(c["section"], 25)}"'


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


def ask(question, user, use_hyde=False, min_score=0.1, use_cache=True, shadow=False, timings=None,
        trace=None):
    trace = trace or Trace()
    groups = USERS[user]
    t = Timer(timings)
    q_vector = None
    trace("user", f'{user}: "{_short(question, 70)}"')
    trace("gateway", f"identity {user} → groups {groups} (demo user table; an identity provider in production)")

    cached, kind, similarity, matched = (None, "off", 0.0, None)
    if use_cache:
        with t("cache: exact (Redis)"):
            cached = exact_lookup(question, groups)
        if cached:
            kind, similarity, matched = "exact", 1.0, question
            trace("gateway", "exact cache (Redis): HIT, same question asked by the same groups")
        else:
            trace("gateway", "exact cache (Redis): miss")
            with t("load embedder"):
                get_embedder()
            with t("embed question"):
                q_vector = embed(question)
            near = {}
            with t("cache: semantic (OpenSearch)"):
                cached, similarity, matched = semantic_lookup(q_vector, groups, near)
            kind = "semantic" if cached else "miss"
            if near:
                trace("gateway", f"semantic cache (OpenSearch): {'HIT' if cached else 'miss'}, closest earlier "
                                 f'question "{_short(near["closest"], 45)}" cosine {near["cosine"]:.2f} '
                                 f"({'≥' if cached else '<'} {near['threshold']})")
            else:
                trace("gateway", "semantic cache (OpenSearch): miss, no earlier questions for these groups")
        if cached and not shadow:
            trace("gateway", "answered from the cache: ③–⑥ skipped")
            return {**cached, "cache": kind, "similarity": round(similarity, 3)}
    else:
        trace("gateway", "cache skipped (--no-cache)")

    result = _answer(question, groups, use_hyde, min_score, t.timings, trace)

    if cached and shadow and kind == "semantic":
        r.lpush("cache:shadow", json.dumps({
            "question": question, "cached_question": matched,
            "cached_answer": cached["answer"], "fresh_answer": result["answer"],
            "similarity": similarity,
        }))
    if use_cache and result["chunks"]:        # never cache not-found answers
        with t("save to cache"):
            store(question, q_vector or embed(question), groups, result)
        trace("gateway", "answer saved to both caches for the next person in these groups")
    elif use_cache:
        trace("gateway", "not-found answers are never cached")
    return {**result, "cache": kind, "similarity": round(similarity, 3)}


if __name__ == "__main__":
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    words = [a for a in sys.argv[1:] if not a.startswith("--")]
    user, question = words[0], " ".join(words[1:])
    started, timings = time.perf_counter(), {}
    print("── the question's path, box by box (architecture slide) " + "─" * 20, flush=True)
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
