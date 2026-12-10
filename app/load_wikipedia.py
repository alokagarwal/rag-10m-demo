"""Queue Wikipedia articles for the scaling demo.

    load_wikipedia.py N [SKIP]   # queue N articles, after skipping the first SKIP (default 0)

`make wiki N=100 SKIP=2000` queues 100 new articles on top of 2,000 you already have.
"""
import json, sys
import redis
from datasets import load_dataset
from config import REDIS_URL, QUEUE

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000
skip = int(sys.argv[2]) if len(sys.argv) > 2 else 0
r = redis.Redis.from_url(REDIS_URL)
stream = load_dataset("wikimedia/wikipedia", "20231101.en", split="train", streaming=True)

pipe, queued, seen = r.pipeline(transaction=False), 0, 0
for article in stream:
    if len(article["text"]) < 500:          # skip stubs
        continue
    seen += 1
    if seen <= skip:                        # already loaded in an earlier run
        continue
    pipe.lpush(QUEUE, json.dumps({
        "doc_id": f"wiki/{article['id']}",
        "title": article["title"],
        "text": article["text"],
        "allowed_groups": ["everyone"],
    }))
    queued += 1
    if limit <= 200:                        # small demo runs: show every article queued
        print(f"queued wiki/{article['id']:<10} {article['title'][:60]}")
    if queued % 500 == 0:
        pipe.execute()
        print(f"queued {queued}")
    if queued >= limit:
        break
pipe.execute()
print(f"done: queued {queued} articles" + (f" (after skipping the first {skip})" if skip else ""))