import json
from cache import r, stats
from judge import cache_hit_ok

print(stats())
samples = [json.loads(x) for x in r.lrange("cache:shadow", 0, 99)]
wrong = sum(
    cache_hit_ok(s["question"], s["cached_question"], s["cached_answer"]).get("verdict") != "yes"
    for s in samples
)
if samples:
    print(f"false-hit rate: {wrong / len(samples):.1%} over {len(samples)} samples")