import sys
from opensearchpy import OpenSearch
from config import OPENSEARCH_URL, INDEX_ALIAS, EMBED_DIM

client = OpenSearch(OPENSEARCH_URL)
version = sys.argv[1] if len(sys.argv) > 1 else "v1"
switch_alias = "--no-switch" not in sys.argv
index = f"{INDEX_ALIAS}-{version}"

body = {
    "settings": {
        "index": {
            "knn": True,
            "number_of_shards": 2,
            "number_of_replicas": 0,     # raise to 1+ after the backfill
            "refresh_interval": "30s",   # fewer refreshes = faster bulk loads
        }
    },
    "mappings": {
        "properties": {
            "doc_id": {"type": "keyword"},
            "chunk_no": {"type": "integer"},
            "title": {"type": "text"},
            "section": {"type": "text"},
            "text": {"type": "text"},
            "allowed_groups": {"type": "keyword"},
            "embedding": {
                "type": "knn_vector",
                "dimension": EMBED_DIM,
                "method": {"name": "hnsw", "engine": "lucene", "space_type": "cosinesimil"},
            },
        }
    },
}

if not client.indices.exists(index=index):
    client.indices.create(index=index, body=body)
    print(f"created {index}")

if switch_alias:
    actions = [{"add": {"index": index, "alias": INDEX_ALIAS}}]
    if client.indices.exists_alias(name=INDEX_ALIAS):
        for old in client.indices.get_alias(name=INDEX_ALIAS):
            if old != index:
                actions.insert(0, {"remove": {"index": old, "alias": INDEX_ALIAS}})
    client.indices.update_aliases(body={"actions": actions})
    print(f"alias {INDEX_ALIAS} -> {index}")