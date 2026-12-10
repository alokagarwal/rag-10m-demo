"""Save the index (chunks + vectors) and the worker's document hashes to disk, and load them back.

    backup.py save   [file]     # default backups/docs.jsonl.gz, plus backups/doc_hashes.json
    backup.py load   [file]     # into a fresh cluster: creates docs-v1, bulk-loads, restores the hashes

Nothing is re-embedded on load, so 2,000 articles come back in a minute or two instead of half an hour.
The hashes matter too: with them, re-queuing an article that is already indexed is skipped as unchanged.
"""
import gzip, json, os, pathlib, subprocess, sys, time
import redis
from opensearchpy import OpenSearch, helpers
from config import OPENSEARCH_URL, REDIS_URL, INDEX_ALIAS

ROOT = pathlib.Path(__file__).resolve().parent.parent
os.chdir(ROOT)
search, r = OpenSearch(OPENSEARCH_URL, timeout=120), redis.Redis.from_url(REDIS_URL)
mode = sys.argv[1] if len(sys.argv) > 1 else ""
path = pathlib.Path(sys.argv[2] if len(sys.argv) > 2 else "backups/docs.jsonl.gz")
hashes_path = path.with_name("doc_hashes.json")


def save():
    path.parent.mkdir(parents=True, exist_ok=True)
    started, n = time.time(), 0
    with gzip.open(path, "wt") as f:
        for hit in helpers.scan(search, index=INDEX_ALIAS, query={"query": {"match_all": {}}}, size=500):
            f.write(json.dumps({"_id": hit["_id"], "_source": hit["_source"]}) + "\n")
            n += 1
            if n % 5000 == 0:
                print(f"saved {n} chunks")
    hashes = {k.decode(): r.get(k).decode() for k in r.scan_iter("doc_hash:*", count=1000)}
    hashes_path.write_text(json.dumps(hashes))
    mb = path.stat().st_size / 1e6
    print(f"saved {n} chunks ({mb:.0f} MB) and {len(hashes)} document hashes to {path.parent}/ in {time.time() - started:.0f}s")


def load():
    if not path.exists():
        sys.exit(f"no backup at {path}: run `make backup` first")
    if search.indices.exists_alias(name=INDEX_ALIAS) and search.count(index=INDEX_ALIAS)["count"] > 0 \
            and "--force" not in sys.argv:
        sys.exit(f"the {INDEX_ALIAS} index already has chunks; add --force to load on top of them")
    subprocess.run([sys.executable, "app/create_index.py", "v1"], check=True)   # mapping + alias, as usual

    def actions():
        with gzip.open(path, "rt") as f:
            for line in f:
                doc = json.loads(line)
                yield {"_index": INDEX_ALIAS, "_id": doc["_id"], "_source": doc["_source"]}

    started = time.time()
    ok, _ = helpers.bulk(search, actions(), chunk_size=500, request_timeout=300)
    search.indices.refresh(index=INDEX_ALIAS)
    hashes = json.loads(hashes_path.read_text()) if hashes_path.exists() else {}
    if hashes:
        pipe = r.pipeline(transaction=False)
        for k, v in hashes.items():
            pipe.set(k, v)
        pipe.execute()
    count = search.count(index=INDEX_ALIAS)["count"]
    print(f"loaded {ok} chunks and {len(hashes)} document hashes in {time.time() - started:.0f}s; {INDEX_ALIAS} now holds {count}")


{"save": save, "load": load}.get(mode, lambda: sys.exit(__doc__))()
