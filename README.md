# FastMCP RAG

> 🤖 Built using [Google Antigravity](https://github.com/google/antigravity) coding agent with **Claude Opus 4.6** model, steered by **Suhail**.

A Retrieval-Augmented Generation (RAG) pipeline for [FastMCP](https://gofastmcp.com) documentation. Scrape the docs, chunk them intelligently by heading structure, embed with Gemini, store in ChromaDB, and ask questions grounded in the actual documentation.

## How It Works

```
corpus/*.md  →  chunk_corpus.py  →  chunks.jsonl  →  embed_and_ingest.py  →  ChromaDB  →  ask.py
 (48 docs)       (parse + split)     (409 chunks)      (embed + store)       (vectors)    (query)
```

1. **Scrape** — `scrape_docs.py` fetches `.md` files from [gofastmcp.com](https://gofastmcp.com) into `corpus/`
2. **Chunk** — `chunk_corpus.py` parses markdown by heading hierarchy (`##` → `###` → fixed-size fallback), counts tokens via Gemini API, and writes `chunks.jsonl`
3. **Embed & Ingest** — `embed_and_ingest.py` batch-embeds all chunks using `gemini-embedding-001` (768 dims) and stores them in a local ChromaDB collection
4. **Ask** — `ask.py` embeds the question, retrieves the top-5 relevant chunks from ChromaDB, and generates a grounded answer via Gemini

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Set up your API key

Create a `.env` file in the project root:

```
GOOGLE_API_KEY=your-gemini-api-key-here
```

Get a key at [ai.google.dev](https://ai.google.dev/gemini-api/docs/api-key).

### 3. Scrape the docs (optional — corpus is included)

```bash
python scrape_docs.py
```

### 4. Chunk the corpus

```bash
# Fast local mode (word-count token estimate)
python chunk_corpus.py --local

# Or with Gemini API for exact token counts
python chunk_corpus.py
```

### 5. Embed and ingest into ChromaDB

```bash
python embed_and_ingest.py
```

### 6. Ask questions

```bash
# RAG mode (default) — grounded in the docs
python ask.py "How do I configure OAuth proxy in FastMCP?"

# Plain Gemini for comparison (no RAG)
python ask.py --no-rag "How do I configure OAuth proxy in FastMCP?"

# Interactive mode
python ask.py
```

## Chunking Strategy

The chunker uses a hierarchical approach to produce semantically meaningful chunks:

| Step | Logic |
|---|---|
| **Primary split** | Split at `#` and `##` headings |
| **Sub-split** | If section > 800 tokens, split at `###` subsections |
| **Fallback** | If still > 800 tokens with no structure, fixed-size split with ~50 token overlap |
| **Skip** | Discard chunks under 20 tokens |

- Code blocks are tracked — headings inside `` ``` `` fences are ignored
- Boilerplate doc-index headers are stripped
- Markdown list items are split correctly in the fallback splitter

## Project Structure

```
├── ask.py                  # RAG query interface (+ --no-rag for plain Gemini)
├── chunk_corpus.py         # Markdown chunking pipeline
├── embed_and_ingest.py     # Embedding + ChromaDB ingestion
├── scrape_docs.py          # Doc scraper
├── urls.txt                # Source URLs for scraping
├── requirements.txt        # Python dependencies
├── corpus/                 # Scraped markdown docs (48 files)
│   ├── getting-started/
│   ├── servers/
│   ├── clients/
│   ├── deployment/
│   ├── patterns/
│   └── integrations/
├── chunks.jsonl            # Generated chunks (gitignored)
├── chroma_db/              # ChromaDB storage (gitignored)
└── .env                    # API key (gitignored)
```

## Configuration

Key settings are at the top of each script:

| Setting | Script | Default |
|---|---|---|
| `MAX_TOKENS` | `chunk_corpus.py` | 800 |
| `MIN_TOKENS` | `chunk_corpus.py` | 20 |
| `EMBED_MODEL` | `embed_and_ingest.py` | `gemini-embedding-001` |
| `EMBED_DIMS` | `embed_and_ingest.py` | 768 |
| `LLM_MODEL` | `ask.py` | `gemini-3.6-flash` |
| `TOP_K` | `ask.py` | 5 |

## License

MIT
