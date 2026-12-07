import json, re
from query import ask, NOT_FOUND
from judge import grounded, citations_supported

cases = [json.loads(line) for line in open("evals/golden.jsonl") if line.strip()]
passed = 0

for case in cases:
    result = ask(case["question"], case["user"], use_cache=False)   # always test the live path
    answer, chunks = result["answer"], result["chunks"]
    checks = {}

    if "expect" in case:
        checks["correct"] = case["expect"].lower() in answer.lower()
    if case.get("expect_refusal"):
        checks["refused"] = answer == NOT_FOUND or bool(re.search(r"couldn.t find|not in the documents", answer, re.I))
    if "forbidden_doc" in case:
        checks["permissions"] = all(c["doc_id"] != case["forbidden_doc"] for c in chunks)
    if chunks:
        checks["citations_valid"] = not result["invalid_citations"]
        checks["citations_supported"] = all(
            r.get("verdict") == "yes" for r in citations_supported(answer, chunks))
        checks["grounded"] = grounded(case["question"], answer, chunks).get("verdict") == "yes"

    ok = all(checks.values())
    passed += ok
    print(f"{'PASS' if ok else 'FAIL'}  [{case['user']}] {case['question']}  {checks}")

print(f"\n{passed}/{len(cases)} passed")