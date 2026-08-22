"""
Embedding + ChromaDB Ingestion for FastMCP RAG.

Reads chunks.jsonl, embeds all chunks via Gemini's batch embedding API,
and stores them in a local ChromaDB collection with metadata.

Usage:
    python embed_and_ingest.py

Requires:
    pip install google-genai chromadb
    Environment variable: GOOGLE_API_KEY (or .env file)
"""

import json
import logging
import os
import time
from pathlib import Path

import chromadb
from google import genai
from google.genai import types

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CHUNKS_FILE = Path("chunks.jsonl")
CHROMA_DIR = "./chroma_db"
COLLECTION_NAME = "fastmcp_docs"

EMBED_MODEL = "gemini-embedding-001"
EMBED_DIMS = 768
BATCH_SIZE = 50  # conservative to avoid rate limits

MAX_RETRIES = 5
INITIAL_BACKOFF = 10  # seconds

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s  %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# .env loader
# ---------------------------------------------------------------------------


def _load_dotenv() -> None:
    """Load key=value pairs from .env file into os.environ."""
    env_path = Path(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip("'\"")
            os.environ.setdefault(key, value)


# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------


def embed_batch(client: genai.Client, texts: list[str]) -> list[list[float]]:
    """Embed a batch of texts in one API call, with retry on rate limits."""
    for attempt in range(MAX_RETRIES):
        try:
            response = client.models.embed_content(
                model=EMBED_MODEL,
                contents=texts,
                config=types.EmbedContentConfig(output_dimensionality=EMBED_DIMS),
            )
            return [emb.values for emb in response.embeddings]
        except Exception as e:
            if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                wait = INITIAL_BACKOFF * (2 ** attempt)
                logger.warning(f"Rate limited (attempt {attempt + 1}/{MAX_RETRIES}), waiting {wait}s...")
                time.sleep(wait)
            else:
                raise
    raise RuntimeError(f"Failed after {MAX_RETRIES} retries")


def embed_all(client: genai.Client, chunks: list[dict]) -> list[list[float]]:
    """Embed all chunks in batches of BATCH_SIZE."""
    all_embeddings: list[list[float]] = []
    texts = [c["text"] for c in chunks]
    total_batches = -(-len(texts) // BATCH_SIZE)  # ceiling division

    for i in range(0, len(texts), BATCH_SIZE):
        batch = texts[i : i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        logger.info(f"Embedding batch {batch_num}/{total_batches} ({len(batch)} chunks)")
        embeddings = embed_batch(client, batch)
        all_embeddings.extend(embeddings)
        if batch_num < total_batches:
            time.sleep(1)  # 1s pause between batches to respect rate limits

    return all_embeddings


# ---------------------------------------------------------------------------
# ChromaDB ingestion
# ---------------------------------------------------------------------------


def ingest(chunks: list[dict], embeddings: list[list[float]]) -> chromadb.Collection:
    """Store chunks + embeddings in ChromaDB."""
    client = chromadb.PersistentClient(path=CHROMA_DIR)

    # Delete and recreate for clean state
    try:
        client.delete_collection(COLLECTION_NAME)
        logger.info(f"Deleted existing collection '{COLLECTION_NAME}'")
    except Exception:
        pass

    collection = client.create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )
    logger.info(f"Created collection '{COLLECTION_NAME}' (cosine similarity)")

    # ChromaDB supports batch upsert — add all at once
    collection.add(
        ids=[c["id"] for c in chunks],
        embeddings=embeddings,
        documents=[c["text"] for c in chunks],
        metadatas=[
            {
                "source_file": c["source_file"],
                "heading_path": c["heading_path"],
                "token_count": c["token_count"],
            }
            for c in chunks
        ],
    )
    logger.info(f"Added {len(chunks)} documents to collection")

    return collection


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


def verify(collection: chromadb.Collection, embeddings: list[list[float]], chunks: list[dict]) -> None:
    """Run smoke tests on the ingested collection."""
    count = collection.count()
    assert count == len(chunks), f"Expected {len(chunks)} documents, got {count}"
    logger.info(f"✓ Collection count: {count}")

    # Verify a sample record
    sample_id = chunks[0]["id"]
    sample = collection.get(ids=[sample_id], include=["documents", "metadatas", "embeddings"])
    assert sample["documents"][0], "Missing document text"
    assert sample["metadatas"][0]["source_file"], "Missing source_file metadata"
    assert sample["metadatas"][0]["heading_path"], "Missing heading_path metadata"
    assert len(sample["embeddings"][0]) == EMBED_DIMS, f"Expected {EMBED_DIMS} dims"
    logger.info(f"✓ Sample record '{sample_id}' has all fields")

    # Semantic search smoke test
    results = collection.query(
        query_embeddings=[embeddings[0]],
        n_results=3,
    )
    logger.info("✓ Similarity search works. Top 3 for first chunk:")
    for id_, dist in zip(results["ids"][0], results["distances"][0]):
        logger.info(f"    {id_}  (distance: {dist:.4f})")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    _load_dotenv()

    # Load chunks
    if not CHUNKS_FILE.exists():
        logger.error(f"Chunks file not found: {CHUNKS_FILE}")
        logger.error("Run chunk_corpus.py first to generate it.")
        return

    with open(CHUNKS_FILE) as f:
        chunks = [json.loads(line) for line in f]
    logger.info(f"Loaded {len(chunks)} chunks from {CHUNKS_FILE}")

    # Embed
    client = genai.Client()
    logger.info(f"Embedding model: {EMBED_MODEL} ({EMBED_DIMS} dims)")
    embeddings = embed_all(client, chunks)
    logger.info(f"Generated {len(embeddings)} embeddings")

    # Ingest
    collection = ingest(chunks, embeddings)

    # Verify
    verify(collection, embeddings, chunks)

    # Summary
    print("\n" + "=" * 50)
    print("       EMBEDDING + INGESTION COMPLETE")
    print("=" * 50)
    print(f"  Chunks embedded:       {len(chunks)}")
    print(f"  Embedding model:       {EMBED_MODEL}")
    print(f"  Dimensions:            {EMBED_DIMS}")
    print(f"  API calls:             {-(-len(chunks) // BATCH_SIZE)}")
    print(f"  ChromaDB collection:   {COLLECTION_NAME}")
    print(f"  ChromaDB path:         {CHROMA_DIR}")
    print(f"  Collection count:      {collection.count()}")
    print("=" * 50)


if __name__ == "__main__":
    main()
