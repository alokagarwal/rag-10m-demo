import re

MARKER = re.compile(r"\[(\d+)\]")

def extract_citations(answer, chunks):
    """Return (sources, invalid_markers). Sources are the chunks the answer actually cites."""
    cited = [int(n) for n in MARKER.findall(answer)]
    invalid = sorted({n for n in cited if n < 1 or n > len(chunks)})
    sources = []
    for n in sorted(set(cited) - set(invalid)):
        c = chunks[n - 1]
        sources.append({"marker": n, "doc_id": c["doc_id"],
                        "title": c["title"], "section": c["section"]})
    return sources, invalid

def sentences_with_markers(answer):
    """Split the answer into (sentence, [markers]) pairs for per-claim checking."""
    parts = re.split(r"(?<=[.!?])\s+", answer.strip())
    return [(s, [int(n) for n in MARKER.findall(s)]) for s in parts if s]