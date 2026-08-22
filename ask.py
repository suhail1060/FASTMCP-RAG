"""
Ask questions about FastMCP docs — with or without RAG.

Usage:
    python ask.py "How do I create a tool?"        # RAG mode (default)
    python ask.py --no-rag "What is FastMCP?"      # plain Gemini, no context
    python ask.py                                   # interactive RAG mode
"""

import os
import sys
from pathlib import Path

import chromadb
from google import genai
from google.genai import types

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CHROMA_DIR = "./chroma_db"
COLLECTION_NAME = "fastmcp_docs"
EMBED_MODEL = "gemini-embedding-001"
EMBED_DIMS = 768
LLM_MODEL = "gemini-3.6-flash"
TOP_K = 5

SYSTEM_PROMPT = """\
You are a helpful assistant that answers questions about FastMCP — \
the Python framework for building MCP (Model Context Protocol) servers and clients.

You MUST answer based ONLY on the provided context chunks. \
If the context doesn't contain enough information to answer, say so clearly — do not make things up.

When referencing information, mention the source file and heading."""

# ---------------------------------------------------------------------------
# .env loader
# ---------------------------------------------------------------------------


def _load_dotenv() -> None:
    env_path = Path(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


# ---------------------------------------------------------------------------
# RAG pipeline
# ---------------------------------------------------------------------------


def ask_rag(question: str, client: genai.Client, collection) -> str:
    """Retrieve relevant chunks and generate a grounded answer."""

    # 1. Embed the question
    resp = client.models.embed_content(
        model=EMBED_MODEL,
        contents=[question],
        config=types.EmbedContentConfig(output_dimensionality=EMBED_DIMS),
    )
    query_emb = resp.embeddings[0].values

    # 2. Retrieve top-K chunks
    results = collection.query(query_embeddings=[query_emb], n_results=TOP_K)

    # 3. Build context
    context_parts = []
    for i, (doc, meta) in enumerate(
        zip(results["documents"][0], results["metadatas"][0])
    ):
        context_parts.append(
            f"--- Chunk {i+1} ---\n"
            f"Source: {meta['source_file']}\n"
            f"Section: {meta['heading_path']}\n"
            f"Content:\n{doc}\n"
        )
    context = "\n".join(context_parts)

    # 4. Generate answer
    prompt = f"""Context:
{context}

Question: {question}

Answer based only on the context above."""

    response = client.models.generate_content(
        model=LLM_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            temperature=0.2,
        ),
    )

    # 5. Print sources
    print(f"\n📚 Sources ({TOP_K} chunks retrieved):")
    for meta, dist in zip(results["metadatas"][0], results["distances"][0]):
        print(
            f"   {meta['source_file']:40s}  "
            f"{meta['heading_path'][:40]:40s}  "
            f"(dist: {dist:.3f})"
        )
    print()

    return response.text


def ask_plain(question: str, client: genai.Client) -> str:
    """Ask Gemini directly — no context."""
    response = client.models.generate_content(
        model=LLM_MODEL,
        contents=question,
        config=types.GenerateContentConfig(temperature=0.2),
    )
    return response.text


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    _load_dotenv()

    # Parse --no-rag flag
    args = [a for a in sys.argv[1:] if a != "--no-rag"]
    use_rag = "--no-rag" not in sys.argv

    client = genai.Client()
    collection = None

    if use_rag:
        db = chromadb.PersistentClient(path=CHROMA_DIR)
        collection = db.get_collection(COLLECTION_NAME)
        mode = f"RAG mode ({collection.count()} chunks in ChromaDB)"
    else:
        mode = "Plain Gemini (no RAG)"

    # Single question from CLI args
    if args:
        question = " ".join(args)
        print(f"\n🔧 {mode}")
        print(f"❓ {question}\n")
        if use_rag:
            answer = ask_rag(question, client, collection)
        else:
            answer = ask_plain(question, client)
        print(f"💬 {answer}")
        return

    # Interactive mode
    print(f"FastMCP Q&A — {mode}")
    print("Type 'quit' to exit\n")
    while True:
        try:
            question = input("❓ ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question or question.lower() in ("quit", "exit", "q"):
            break
        if use_rag:
            answer = ask_rag(question, client, collection)
        else:
            answer = ask_plain(question, client)
        print(f"\n💬 {answer}\n")


if __name__ == "__main__":
    main()
