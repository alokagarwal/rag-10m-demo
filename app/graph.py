"""The RAG query path as a LangGraph graph, built from LangChain components."""
import functools, sys
from typing import TypedDict

from opensearchpy import OpenSearch
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.retrievers import BaseRetriever
from langchain_huggingface import HuggingFaceEmbeddings
from sentence_transformers import CrossEncoder
from langchain_ollama import ChatOllama
from langgraph.graph import StateGraph, START, END

from config import (OPENSEARCH_URL, INDEX_ALIAS, EMBED_MODEL, EMBED_DIM,
                    RERANK_MODEL, OLLAMA_URL, LLM_MODEL,
                    RERANK_POOL, RERANK_MAX_LENGTH, TORCH_THREADS, TOP_N)
from cache import lookup, store, ensure_index
from citations import extract_citations

# Demo users and their groups. In production these come from your identity provider.
USERS = {"alok": ["everyone"], "hana": ["everyone", "hr"]}
NOT_FOUND = "I couldn't find that in the documents I can access."
MIN_SCORE = 0.1   # tune on your own data

search = OpenSearch(OPENSEARCH_URL)
embeddings = HuggingFaceEmbeddings(model_name=EMBED_MODEL,
                                   encode_kwargs={"normalize_embeddings": True})


@functools.cache
def get_reranker():                      # loaded on first use: a cache hit never needs it
    import torch
    torch.set_num_threads(TORCH_THREADS)  # leave CPU for Ollama and Docker
    return CrossEncoder(RERANK_MODEL, max_length=RERANK_MAX_LENGTH)    # same settings as query.py


llm = ChatOllama(model=LLM_MODEL, base_url=OLLAMA_URL, temperature=0)
ensure_index(EMBED_DIM)


# ---------- A LangChain retriever: hybrid search + permission filter + RRF ----------

class HybridRetriever(BaseRetriever):
    groups: list[str]
    k: int = 100

    def _search(self, body):
        return search.search(index=INDEX_ALIAS, body=body)["hits"]["hits"]

    def _get_relevant_documents(self, query: str, *,
                                run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        acl = {"terms": {"allowed_groups": self.groups}}     # filter INSIDE the search
        keyword = self._search({
            "size": self.k, "_source": {"excludes": ["embedding"]},
            "query": {"bool": {
                "must": {"multi_match": {"query": query,
                                          "fields": ["title^2", "section^2", "text"]}},
                "filter": acl,
            }},
        })
        vector = self._search({
            "size": self.k, "_source": {"excludes": ["embedding"]},
            "query": {"knn": {"embedding": {
                "vector": embeddings.embed_query(query), "k": self.k, "filter": acl,
            }}},
        })

        scores, sources = {}, {}                              # Reciprocal Rank Fusion
        for results in (keyword, vector):
            for rank, hit in enumerate(results, start=1):
                scores[hit["_id"]] = scores.get(hit["_id"], 0.0) + 1.0 / (60 + rank)
                sources[hit["_id"]] = hit["_source"]
        ranked = sorted(scores, key=scores.get, reverse=True)
        return [
            Document(
                page_content=sources[i]["text"],
                metadata={**{k: v for k, v in sources[i].items() if k != "text"},
                          "id": i, "rrf_score": scores[i]},
            )
            for i in ranked
        ]


# ---------- LangChain chains ----------

rewrite_chain = (
    ChatPromptTemplate.from_template(
        "Rewrite this question as a clear, standalone search query. "
        "Expand any acronyms. Return only the query.\n\nQuestion: {question}")
    | llm | StrOutputParser()
)

answer_chain = (
    ChatPromptTemplate.from_messages([
        ("system",
         "Answer the question using ONLY the documents provided. "
         "After each fact, cite the document number in brackets, like [1]. "
         "If the answer is not in the documents, reply exactly: {not_found}"),
        ("human", "Documents:\n{context}\n\nQuestion: {question}\n"
                  "If you answer, use one or two sentences and put the document number "
                  "in brackets after each fact, like [1]."),
    ])
    | llm | StrOutputParser()
)


# ---------- LangGraph state and nodes ----------

class RAGState(TypedDict, total=False):
    question: str
    user: str
    groups: list[str]
    vector: list[float]
    cache: str
    query: str
    docs: list[Document]
    top_score: float
    answer: str
    sources: list[dict]


def as_chunks(docs):
    return [{**d.metadata, "text": d.page_content} for d in docs]


def check_cache(state: RAGState):
    groups = USERS[state["user"]]
    vector = embeddings.embed_query(state["question"])
    cached, kind, _, _ = lookup(state["question"], vector, groups)
    update = {"groups": groups, "vector": vector, "cache": kind}
    if cached:
        update.update(answer=cached["answer"], sources=cached.get("sources", []))
    return update


def rewrite(state: RAGState):
    return {"query": rewrite_chain.invoke({"question": state["question"]})}


def retrieve(state: RAGState):
    docs = HybridRetriever(groups=state["groups"]).invoke(state["query"])
    return {"docs": docs}


POOL = RERANK_POOL


def rerank(state: RAGState):
    pool, top_n = POOL, TOP_N
    candidates = state["docs"][:pool]
    if not candidates:
        return {"docs": [], "top_score": 0.0}
    scores = get_reranker().predict([(state["query"], d.page_content) for d in candidates])
    best = sorted(zip(candidates, scores), key=lambda pair: pair[1], reverse=True)[:top_n]
    for doc, score in best:
        doc.metadata["rerank_score"] = float(score)
    return {"docs": [doc for doc, _ in best], "top_score": float(best[0][1])}


def refuse(state: RAGState):
    return {"answer": NOT_FOUND, "sources": []}


def generate(state: RAGState):
    context = "\n\n".join(
        f"[{i}] ({d.metadata['title']} > {d.metadata['section']})\n{d.page_content}"
        for i, d in enumerate(state["docs"], start=1)
    )
    answer = answer_chain.invoke({"context": context, "question": state["question"],
                                  "not_found": NOT_FOUND})
    sources, _ = extract_citations(answer, as_chunks(state["docs"]))
    return {"answer": answer, "sources": sources}


def save_cache(state: RAGState):
    store(state["question"], state["vector"], state["groups"], {
        "answer": state["answer"], "query": state["query"],
        "chunks": as_chunks(state["docs"]), "sources": state["sources"],
    })
    return {}


# ---------- The graph ----------

graph = StateGraph(RAGState)
for name, node in [("check_cache", check_cache), ("rewrite", rewrite),
                   ("retrieve", retrieve), ("rerank", rerank), ("refuse", refuse),
                   ("generate", generate), ("save_cache", save_cache)]:
    graph.add_node(name, node)

graph.add_edge(START, "check_cache")
graph.add_conditional_edges(
    "check_cache",
    lambda s: "hit" if s["cache"] in ("exact", "semantic") else "miss",
    {"hit": END, "miss": "rewrite"},
)
graph.add_edge("rewrite", "retrieve")
graph.add_edge("retrieve", "rerank")
graph.add_conditional_edges(
    "rerank",
    lambda s: "weak" if s["top_score"] < MIN_SCORE else "strong",
    {"weak": "refuse", "strong": "generate"},
)
graph.add_edge("refuse", END)
graph.add_edge("generate", "save_cache")
graph.add_edge("save_cache", END)

rag = graph.compile()


if __name__ == "__main__":
    if "--draw" in sys.argv:                  # print the graph as Mermaid for the video
        print(rag.get_graph().draw_mermaid())
        sys.exit()

    user, question = sys.argv[1], " ".join(sys.argv[2:])
    final = {}
    for step in rag.stream({"question": question, "user": user}, stream_mode="updates"):
        for node, update in step.items():
            print(f"→ {node}")                 # shows the path each question takes
            final.update(update or {})

    print(f"\n{final.get('answer', '')}\n")
    for s in final.get("sources", []):
        print(f"  [{s['marker']}] {s['doc_id']} > {s['section']}")