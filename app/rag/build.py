"""Build the index snapshot: download BOFiP, chunk, embed, write data/rag.

    uv run python -m app.rag.build             # needs GEMINI_API_KEY
    uv run python -m app.rag.build --dry-run   # download and chunk only, no API calls

Embeddings are cached (.cache/embeddings.jsonl), so after a quota error the same command
resumes where it stopped. The snapshot is written only when every chunk has a vector.
Then load it with `python -m app.rag.load`.
"""

import argparse
import logging
import sys
from datetime import UTC, datetime

from app.core.config import get_settings
from app.rag import snapshot, sources
from app.rag.chunking import chunk_document
from app.rag.embed import EmbeddingError, GeminiEmbedder

# Resumable cache of document vectors (gitignored): a quota stop loses nothing.
BUILD_CACHE = snapshot.RAG_DIR.parents[1] / ".cache" / "embeddings.jsonl"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="download and chunk only")
    parser.add_argument("--batch-size", type=int, default=50)
    # Free tier: 100 embedding requests per minute, and every text in a batch counts as
    # one request. 50 texts every 31 s stays under it.
    parser.add_argument("--pause", type=float, default=31.0, help="seconds between batches")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    docs = sources.download()
    chunks = [c for d in docs for c in chunk_document(d)]
    chars = sum(len(c.text_for_embedding()) for c in chunks)
    print(f"{len(docs)} documents, {len(chunks)} chunks, {chars} characters")
    if args.dry_run:
        return 0

    s = get_settings()
    embedder = GeminiEmbedder(
        api_key=s.gemini_api_key.get_secret_value() if s.gemini_api_key else None,
        model=s.gemini_embedding_model,
        dim=s.gemini_embedding_dim,
        cache_path=BUILD_CACHE,
        batch_size=args.batch_size,
        pause_seconds=args.pause,
    )
    try:
        vectors = embedder.embed([c.text_for_embedding() for c in chunks], "document")
    except EmbeddingError as exc:
        print(f"Embedding stopped: {str(exc)[:300]}", file=sys.stderr)
        print("Vectors so far are cached; run the same command again later.", file=sys.stderr)
        return 1

    manifest = snapshot.save(
        chunks,
        vectors,
        {
            "source": sources.SOURCE_NAME,
            "publisher": "DGFiP",
            "dataset": sources.DATASET_URL,
            "licence": sources.LICENCE,
            "dataset_modified": sources.dataset_modified(),
            "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "prefixes": list(sources.PREFIXES),
            "document_count": len(docs),
            "embedding_model": s.gemini_embedding_model,
        },
    )
    print(f"Snapshot written: {manifest['chunk_count']} chunks, version {manifest['version'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
