from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter

HEADERS = [("#", "h1"), ("##", "h2"), ("###", "h3")]

def chunk_markdown(text, title, max_chars=2000, overlap=200):
    """Split on headings first, then cap each section's size with overlap."""
    sections = MarkdownHeaderTextSplitter(headers_to_split_on=HEADERS).split_text(text)
    splitter = RecursiveCharacterTextSplitter(chunk_size=max_chars, chunk_overlap=overlap)
    chunks = []
    for doc in splitter.split_documents(sections):
        path = [doc.metadata[k] for k in ("h1", "h2", "h3") if k in doc.metadata]
        heading = path[-1] if path else title
        chunks.append({"section": heading,
                       "text": f"{title} > {' > '.join(path) or title}\n\n{doc.page_content}"})
    return chunks