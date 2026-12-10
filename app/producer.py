import json, pathlib, sys
import redis
from config import REDIS_URL, QUEUE

r = redis.Redis.from_url(REDIS_URL)
root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "data/docs")

count = 0
for path in root.rglob("*.md"):
    group = path.parent.name               # data/docs/hr/x.md -> "hr"
    job = {
        "doc_id": f"{group}/{path.stem}",
        "title": path.stem.replace("-", " ").title(),
        "text": path.read_text(encoding="utf-8"),
        "allowed_groups": [group],
    }
    r.lpush(QUEUE, json.dumps(job))
    count += 1
    print(f"queued {job['doc_id']:<32} groups={group:<10} {len(job['text']):,} chars")
print(f"queued {count} documents")