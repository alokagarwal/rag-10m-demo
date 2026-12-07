import json
from query import llm
from citations import sentences_with_markers

def _judge(prompt):
    try:
        return json.loads(llm(prompt, json_mode=True))
    except json.JSONDecodeError:
        return {"verdict": "error"}

def grounded(question, answer, chunks):
    """Is every fact in the answer supported by the retrieved chunks?"""
    context = "\n\n".join(f"[{i}] {c['text']}" for i, c in enumerate(chunks, 1))
    return _judge(f"""You are checking an answer for hallucinations.

Documents:
{context}

Question: {question}
Answer: {answer}

Is EVERY fact in the answer supported by the documents?
Respond as JSON: {{"verdict": "yes" or "no", "unsupported": ["..."], "reason": "..."}}""")

def citations_supported(answer, chunks):
    """For each sentence with a marker, does the cited chunk say that?"""
    results = []
    for sentence, markers in sentences_with_markers(answer):
        for n in markers:
            if not 1 <= n <= len(chunks):
                results.append({"sentence": sentence, "marker": n, "verdict": "invalid"})
                continue
            verdict = _judge(f"""Source:
{chunks[n - 1]['text']}

Claim: {sentence}

Does the source directly support the claim?
Respond as JSON: {{"verdict": "yes" or "no", "reason": "..."}}""")
            results.append({"sentence": sentence, "marker": n, **verdict})
    return results

def relevant(question, answer):
    """Does the answer address the question that was asked?"""
    return _judge(f"""Question: {question}
Answer: {answer}

Does the answer directly address the question asked?
Respond as JSON: {{"verdict": "yes" or "no", "reason": "..."}}""")

def cache_hit_ok(new_question, cached_question, cached_answer):
    """Semantic cache check: does the stored answer fit the new question?"""
    return _judge(f"""A cached answer was returned for a new question.

New question: {new_question}
Cached question: {cached_question}
Cached answer: {cached_answer}

Is the cached answer fully correct for the NEW question?
Respond as JSON: {{"verdict": "yes" or "no", "reason": "..."}}""")

def compare(question, answer_a, answer_b):
    """Pairwise A/B, run twice with positions swapped."""
    def winner(first, second):
        out = _judge(f"""Question: {question}

Answer 1: {first}

Answer 2: {second}

Which answer is more correct and helpful?
Respond as JSON: {{"winner": 1 or 2, "reason": "..."}}""")
        return int(out.get("winner", 0))
    a_wins = (winner(answer_a, answer_b) == 1) + (winner(answer_b, answer_a) == 2)
    return "A" if a_wins == 2 else "B" if a_wins == 0 else "tie"