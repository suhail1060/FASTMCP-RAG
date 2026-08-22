"""
Markdown Chunking Pipeline for FastMCP RAG.

Reads all .md files from corpus/, splits them into semantically meaningful
chunks by heading structure, counts tokens via the Gemini API, and writes
a chunks.jsonl output file.

Usage:
    python chunk_corpus.py              # Uses Gemini API (needs GOOGLE_API_KEY)
    python chunk_corpus.py --local      # Uses local word-count estimate (~0.75 tokens/word)

Requires:
    pip install google-genai
    Environment variable: GOOGLE_API_KEY  (not needed with --local)
"""

import argparse
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

CORPUS_DIR = Path("corpus")
OUTPUT_FILE = Path("chunks.jsonl")

TOKEN_MODEL = "gemini-3.6-flash"
MAX_TOKENS = 800
MIN_TOKENS = 20
OVERLAP_TOKENS = 50

# Files to skip (relative to CORPUS_DIR) — not useful for RAG
SKIP_FILES = {"changelog.md", "updates.md"}

# Small delay between API calls to avoid rate-limiting
API_DELAY = 0.05

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s  %(message)s",
)
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Token counting with cache
# ---------------------------------------------------------------------------

_client = None
_use_local = False
_token_cache: dict[str, int] = {}
_cache_hits = 0
_cache_misses = 0

CACHE_FILE = Path(".token_cache.json")


def _load_cache() -> None:
    """Load token cache from disk."""
    global _token_cache
    if CACHE_FILE.exists():
        try:
            _token_cache = json.loads(CACHE_FILE.read_text())
            logger.info(f"Loaded token cache with {len(_token_cache)} entries")
        except (json.JSONDecodeError, OSError):
            _token_cache = {}


def _save_cache() -> None:
    """Persist token cache to disk."""
    CACHE_FILE.write_text(json.dumps(_token_cache))
    logger.info(f"Saved token cache ({len(_token_cache)} entries)")


def _get_client():
    global _client
    if _client is None:
        from google import genai

        _client = genai.Client()
    return _client


def _local_token_estimate(text: str) -> int:
    """Estimate token count using a word-count heuristic (~1.3 tokens per word)."""
    words = len(text.split())
    return max(1, int(words * 1.3))


def _text_hash(text: str) -> str:
    """Fast hash for cache key."""
    import hashlib

    return hashlib.sha256(text.encode()).hexdigest()[:16]


def count_tokens(text: str) -> int:
    """Count tokens — via Gemini API (with cache) or local estimate."""
    global _cache_hits, _cache_misses

    if _use_local:
        return _local_token_estimate(text)

    key = _text_hash(text)
    if key in _token_cache:
        _cache_hits += 1
        return _token_cache[key]

    _cache_misses += 1
    response = _get_client().models.count_tokens(
        model=TOKEN_MODEL,
        contents=text,
    )
    time.sleep(API_DELAY)
    result = response.total_tokens
    _token_cache[key] = result
    return result


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Section:
    """A heading-delimited section of a markdown file."""

    heading: str  # e.g. "## The @tool Decorator"
    heading_level: int  # 1 for #, 2 for ##, etc.
    body_lines: list[str] = field(default_factory=list)  # lines *after* heading
    subsections: list["Section"] = field(default_factory=list)

    @property
    def full_text(self) -> str:
        """Heading line + body text (no subsections)."""
        parts = [self.heading] if self.heading else []
        parts.extend(self.body_lines)
        return "\n".join(parts)

    @property
    def full_text_recursive(self) -> str:
        """Full text including all nested subsection text."""
        parts = [self.full_text]
        for sub in self.subsections:
            parts.append(sub.full_text_recursive)
        return "\n".join(parts)


@dataclass
class Chunk:
    id: str
    source_file: str
    heading_path: str
    text: str
    token_count: int


# ---------------------------------------------------------------------------
# Markdown parser
# ---------------------------------------------------------------------------

# Matches lines like  # Heading  ## Heading  ### Heading  #### Heading
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")


def _strip_leading_blockquote(lines: list[str]) -> list[str]:
    """Remove the boilerplate doc-index blockquote at the top of each file."""
    idx = 0
    # Skip leading blank lines
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    # Skip contiguous blockquote lines (starting with >)
    while idx < len(lines) and lines[idx].lstrip().startswith(">"):
        idx += 1
    # Skip trailing blank lines after the blockquote
    while idx < len(lines) and not lines[idx].strip():
        idx += 1
    return lines[idx:]


def parse_markdown(text: str) -> list[Section]:
    """
    Parse markdown *text* into a flat list of top-level sections.

    Top-level sections are headed by ``#`` or ``##``.  Each top-level section
    collects ``###`` children as subsections (used later if the section is
    too large).  Code-fenced regions are respected — headings inside
    ``` blocks are **not** treated as real headings.
    """
    lines = text.splitlines()
    lines = _strip_leading_blockquote(lines)

    sections: list[Section] = []
    current: Section | None = None
    current_sub: Section | None = None
    in_code_block = False

    for line in lines:
        # Track fenced code blocks
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block

        if in_code_block:
            # Inside code block — just append to whatever section we're in
            if current_sub is not None:
                current_sub.body_lines.append(line)
            elif current is not None:
                current.body_lines.append(line)
            continue

        m = _HEADING_RE.match(line)
        if m:
            level = len(m.group(1))
            heading_text = line

            if level <= 2:
                # New top-level section (# or ##)
                # Finalise any open subsection
                if current_sub is not None and current is not None:
                    current.subsections.append(current_sub)
                    current_sub = None
                current = Section(heading=heading_text, heading_level=level)
                sections.append(current)
                continue

            if level == 3 and current is not None:
                # New subsection under current top-level
                if current_sub is not None:
                    current.subsections.append(current_sub)
                current_sub = Section(heading=heading_text, heading_level=level)
                continue

            # #### or deeper — treat as body text of whichever section we're in
            if current_sub is not None:
                current_sub.body_lines.append(line)
            elif current is not None:
                current.body_lines.append(line)
            continue

        # Regular line — append to current subsection or section
        if current_sub is not None:
            current_sub.body_lines.append(line)
        elif current is not None:
            current.body_lines.append(line)
        # Lines before the first heading are discarded (e.g. JSX exports)

    # Finalise the last open subsection
    if current_sub is not None and current is not None:
        current.subsections.append(current_sub)

    return sections


# ---------------------------------------------------------------------------
# Heading path helpers
# ---------------------------------------------------------------------------


def _strip_hashes(heading: str) -> str:
    """'## Foo Bar' → 'Foo Bar'"""
    return re.sub(r"^#+\s*", "", heading).strip()


# ---------------------------------------------------------------------------
# Fixed-size fallback splitter
# ---------------------------------------------------------------------------


def _split_into_paragraphs(text: str) -> list[str]:
    """Split text on blank-line boundaries, keeping paragraph blocks."""
    paragraphs: list[str] = []
    buf: list[str] = []
    for line in text.splitlines():
        if line.strip() == "":
            if buf:
                paragraphs.append("\n".join(buf))
                buf = []
        else:
            buf.append(line)
    if buf:
        paragraphs.append("\n".join(buf))
    return paragraphs


def _split_paragraph_by_sentences(paragraph: str) -> list[str]:
    """Split a large paragraph into smaller fragments.

    Strategy:
    1. Try splitting on markdown list-item boundaries (lines starting with * or -)
    2. Fall back to sentence-ending punctuation
    3. Last resort: split by individual lines
    """
    lines = paragraph.splitlines()

    # If it looks like a list (most lines start with * or -), split by list items
    list_lines = [l for l in lines if re.match(r'\s*[*\-]\s', l)]
    if len(list_lines) > len(lines) * 0.4:
        # Group: each list item (possibly with continuation lines) is a fragment
        fragments: list[str] = []
        buf: list[str] = []
        for line in lines:
            if re.match(r'\s*[*\-]\s', line) and buf:
                fragments.append("\n".join(buf))
                buf = []
            buf.append(line)
        if buf:
            fragments.append("\n".join(buf))
        if len(fragments) > 1:
            return [f for f in fragments if f.strip()]

    # Try sentence splitting
    parts = re.split(r'(?<=[.!?])\s+', paragraph)
    if len(parts) > 1:
        return [p for p in parts if p.strip()]

    # Last resort: split by lines
    return [l for l in lines if l.strip()]


def fixed_size_split(
    text: str,
    heading_path: str,
    source_file: str,
) -> list[dict]:
    """
    Split *text* into chunks of ≤ MAX_TOKENS with ~OVERLAP_TOKENS overlap.

    Returns a list of dicts with keys {text, heading_path, token_count}.
    """
    paragraphs = _split_into_paragraphs(text)
    if not paragraphs:
        return []

    # Explode any paragraph that is itself > MAX_TOKENS into sentences
    units: list[str] = []
    for para in paragraphs:
        para_tokens = count_tokens(para)
        if para_tokens > MAX_TOKENS:
            units.extend(_split_paragraph_by_sentences(para))
        else:
            units.append(para)

    results: list[dict] = []
    current_parts: list[str] = []
    current_tokens = 0

    for unit in units:
        unit_tokens = count_tokens(unit)

        # Check if adding this unit would exceed the limit
        if current_parts:
            trial_text = "\n\n".join(current_parts + [unit])
            trial_tokens = count_tokens(trial_text)
            if trial_tokens > MAX_TOKENS:
                # Flush current chunk
                chunk_text = "\n\n".join(current_parts)
                chunk_tokens = count_tokens(chunk_text)
                results.append(
                    {"text": chunk_text, "heading_path": heading_path, "token_count": chunk_tokens}
                )
                # Overlap: carry forward last part, but only if it's small enough
                overlap_part = current_parts[-1]
                overlap_tokens = count_tokens(overlap_part)
                if overlap_tokens <= OVERLAP_TOKENS:
                    current_parts = [overlap_part]
                    current_tokens = overlap_tokens
                else:
                    current_parts = []
                    current_tokens = 0

        current_parts.append(unit)
        current_tokens += unit_tokens

    # Flush remaining
    if current_parts:
        chunk_text = "\n\n".join(current_parts)
        chunk_tokens = count_tokens(chunk_text)
        # If final chunk is still too big, force-split it one unit at a time
        if chunk_tokens > MAX_TOKENS and len(current_parts) > 1:
            for part in current_parts:
                part_tokens = count_tokens(part)
                if part_tokens >= MIN_TOKENS:
                    results.append(
                        {"text": part, "heading_path": heading_path, "token_count": part_tokens}
                    )
        else:
            results.append(
                {"text": chunk_text, "heading_path": heading_path, "token_count": chunk_tokens}
            )

    return results


# ---------------------------------------------------------------------------
# Main chunking logic
# ---------------------------------------------------------------------------


@dataclass
class ChunkingStats:
    files_processed: int = 0
    total_chunks: int = 0
    total_tokens: int = 0
    min_tokens: int = 999_999
    max_tokens: int = 0
    skipped_small: int = 0
    fallback_splits: list[str] = field(default_factory=list)


def _process_section(
    section: Section,
    heading_path: str,
    source_file: str,
    chunks: list[Chunk],
    chunk_counter: list[int],  # mutable counter [current_index]
    stats: ChunkingStats,
) -> None:
    """Recursively chunk a section and its subsections."""
    full_text = section.full_text_recursive
    if not full_text.strip():
        return

    token_count = count_tokens(full_text)

    # Small enough — keep as one chunk
    if token_count <= MAX_TOKENS:
        if token_count < MIN_TOKENS:
            stats.skipped_small += 1
            return
        idx = chunk_counter[0]
        chunk_counter[0] += 1
        chunks.append(
            Chunk(
                id=f"{source_file}#{idx}",
                source_file=source_file,
                heading_path=heading_path,
                text=full_text,
                token_count=token_count,
            )
        )
        stats.total_tokens += token_count
        stats.min_tokens = min(stats.min_tokens, token_count)
        stats.max_tokens = max(stats.max_tokens, token_count)
        return

    # Too big — try splitting at subsections
    if section.subsections:
        # Intro text (body of this section before the first subsection)
        intro_text = section.full_text  # heading + body, no subsections
        if intro_text.strip():
            intro_tokens = count_tokens(intro_text)
            if intro_tokens >= MIN_TOKENS:
                if intro_tokens <= MAX_TOKENS:
                    idx = chunk_counter[0]
                    chunk_counter[0] += 1
                    chunks.append(
                        Chunk(
                            id=f"{source_file}#{idx}",
                            source_file=source_file,
                            heading_path=heading_path,
                            text=intro_text,
                            token_count=intro_tokens,
                        )
                    )
                    stats.total_tokens += intro_tokens
                    stats.min_tokens = min(stats.min_tokens, intro_tokens)
                    stats.max_tokens = max(stats.max_tokens, intro_tokens)
                else:
                    # Intro itself is too big — fallback split
                    msg = f"{source_file} @ '{heading_path}' intro ({intro_tokens} tokens)"
                    logger.warning(f"Fallback split: {msg}")
                    stats.fallback_splits.append(msg)
                    for part in fixed_size_split(intro_text, heading_path, source_file):
                        if part["token_count"] < MIN_TOKENS:
                            stats.skipped_small += 1
                            continue
                        idx = chunk_counter[0]
                        chunk_counter[0] += 1
                        chunks.append(
                            Chunk(
                                id=f"{source_file}#{idx}",
                                source_file=source_file,
                                heading_path=part["heading_path"],
                                text=part["text"],
                                token_count=part["token_count"],
                            )
                        )
                        stats.total_tokens += part["token_count"]
                        stats.min_tokens = min(stats.min_tokens, part["token_count"])
                        stats.max_tokens = max(stats.max_tokens, part["token_count"])

        # Process each subsection recursively
        for sub in section.subsections:
            sub_path = f"{heading_path} > {_strip_hashes(sub.heading)}"
            _process_section(sub, sub_path, source_file, chunks, chunk_counter, stats)
        return

    # No subsections and too big — fixed-size fallback
    msg = f"{source_file} @ '{heading_path}' ({token_count} tokens)"
    logger.warning(f"Fallback split: {msg}")
    stats.fallback_splits.append(msg)
    for part in fixed_size_split(full_text, heading_path, source_file):
        if part["token_count"] < MIN_TOKENS:
            stats.skipped_small += 1
            continue
        idx = chunk_counter[0]
        chunk_counter[0] += 1
        chunks.append(
            Chunk(
                id=f"{source_file}#{idx}",
                source_file=source_file,
                heading_path=part["heading_path"],
                text=part["text"],
                token_count=part["token_count"],
            )
        )
        stats.total_tokens += part["token_count"]
        stats.min_tokens = min(stats.min_tokens, part["token_count"])
        stats.max_tokens = max(stats.max_tokens, part["token_count"])


def process_file(filepath: Path, corpus_root: Path, stats: ChunkingStats) -> list[Chunk]:
    """Parse and chunk a single markdown file."""
    relative = filepath.relative_to(corpus_root).as_posix()
    logger.info(f"Processing {relative}")

    text = filepath.read_text(encoding="utf-8")
    sections = parse_markdown(text)

    chunks: list[Chunk] = []
    chunk_counter = [0]  # per-file sequential index

    for section in sections:
        heading_path = _strip_hashes(section.heading)
        _process_section(section, heading_path, relative, chunks, chunk_counter, stats)

    stats.files_processed += 1
    stats.total_chunks += len(chunks)
    return chunks


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _load_dotenv() -> None:
    """Load key=value pairs from .env file into os.environ (no dependencies)."""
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


def main() -> None:
    global _use_local

    parser = argparse.ArgumentParser(description="Chunk markdown corpus for RAG.")
    parser.add_argument(
        "--local",
        action="store_true",
        help="Use local word-count estimate instead of Gemini API for token counting.",
    )
    args = parser.parse_args()
    _use_local = args.local

    if not _use_local:
        _load_dotenv()

    mode = "local estimate (~1.3 tokens/word)" if _use_local else f"Gemini API ({TOKEN_MODEL})"
    logger.info(f"Token counting mode: {mode}")

    if not CORPUS_DIR.is_dir():
        logger.error(f"Corpus directory not found: {CORPUS_DIR}")
        return

    md_files = sorted(CORPUS_DIR.rglob("*.md"))
    if not md_files:
        logger.error(f"No .md files found in {CORPUS_DIR}")
        return

    logger.info(f"Found {len(md_files)} .md files in {CORPUS_DIR}/")

    # Filter out skipped files
    md_files = [f for f in md_files if f.relative_to(CORPUS_DIR).as_posix() not in SKIP_FILES]
    if SKIP_FILES:
        logger.info(f"Skipping {len(SKIP_FILES)} files: {', '.join(sorted(SKIP_FILES))}")

    # Load token cache for API mode
    if not _use_local:
        _load_cache()

    stats = ChunkingStats()
    all_chunks: list[Chunk] = []

    for filepath in md_files:
        file_chunks = process_file(filepath, CORPUS_DIR, stats)
        all_chunks.extend(file_chunks)

    # Save token cache
    if not _use_local:
        _save_cache()

    # Write output
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        for chunk in all_chunks:
            obj = {
                "id": chunk.id,
                "source_file": chunk.source_file,
                "heading_path": chunk.heading_path,
                "text": chunk.text,
                "token_count": chunk.token_count,
            }
            f.write(json.dumps(obj, ensure_ascii=False) + "\n")

    # Summary report
    avg_tokens = stats.total_tokens // stats.total_chunks if stats.total_chunks else 0
    if stats.min_tokens == 999_999:
        stats.min_tokens = 0

    print("\n" + "=" * 50)
    print("           CHUNKING REPORT")
    print("=" * 50)
    print(f"  Token counting:        {mode}")
    print(f"  Files processed:       {stats.files_processed}")
    print(f"  Total chunks:          {stats.total_chunks}")
    print(f"  Avg tokens/chunk:      {avg_tokens}")
    print(f"  Min tokens:            {stats.min_tokens}")
    print(f"  Max tokens:            {stats.max_tokens}")
    print(f"  Fallback splits:       {len(stats.fallback_splits)}")
    if stats.fallback_splits:
        for entry in stats.fallback_splits:
            print(f"    - {entry}")
    print(f"  Skipped (< {MIN_TOKENS} tokens): {stats.skipped_small}")
    if not _use_local:
        print(f"  Cache hits/misses:     {_cache_hits}/{_cache_misses}")
    print(f"  Output written to:     {OUTPUT_FILE}")
    print("=" * 50)


if __name__ == "__main__":
    main()
