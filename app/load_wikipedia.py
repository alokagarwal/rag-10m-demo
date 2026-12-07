import json, sys
import redis
from datasets import load_dataset
from config import REDIS_URL, QUEUE

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000
r = redis.Redis.from_url(REDIS_URL)
stream = load_dataset("wikimedia/wikipedia", "20231101.en", split="train", streaming=True)

pipe, queued = r.pipeline(transaction=False), 0
for article in stream:
    if len(article["text"]) < 500:          # skip stubs
        continue
    pipe.lpush(QUEUE, json.dumps({
        "doc_id": f"wiki/{article['id']}",
        "title": article["title"],
        "text": article["text"],
        "allowed_groups": ["everyone"],
    }))
    queued += 1
    if queued % 500 == 0:
        pipe.execute()
        print(f"queued {queued}")
    if queued >= limit:
        break
pipe.execute()
print(f"done: queued {queued} articles")