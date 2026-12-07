import re

def chunk_markdown(text, title, max_chars=2000, overlap=200):
    """Structure-aware chunking: split on headings, then cap each section's size."""
    sections, lines, heading = [], [], title
    for line in text.splitlines():
        match = re.match(r"^#{1,6}\s+(.*)", line)
        if match:
            if lines:
                sections.append((heading, "\n".join(lines).strip()))
            heading, lines = match.group(1).strip(), []
        else:
            lines.append(line)
    if lines:
        sections.append((heading, "\n".join(lines).strip()))

    chunks = []
    for heading, body in sections:
        start = 0
        while body and start < len(body):
            piece = body[start:start + max_chars]
            chunks.append({"section": heading, "text": f"{title} > {heading}\n\n{piece}"})
            if start + max_chars >= len(body):
                break
            start += max_chars - overlap
    return chunks