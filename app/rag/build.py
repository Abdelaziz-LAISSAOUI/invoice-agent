"""Build the index snapshot: BOFiP and Légifrance chunks with their vectors, in data/rag.

    uv run python -m app.rag.build                  # needs GEMINI_API_KEY
    uv run python -m app.rag.build --dry-run        # chunk only, no API calls
    uv run python -m app.rag.build --refresh-bofip  # download BOFiP again

BOFiP: by default its chunks and vectors are taken from the committed snapshot, so adding
another source does not silently change the BOFiP part (and the evaluation compares like
with like); `--refresh-bofip` downloads the publications in force again.
Légifrance: articles come from data/rag/legifrance_articles.jsonl, written by
`python -m app.rag.legifrance`, so no PISTE credentials are needed here.

Embeddings are cached (.cache/embeddings.jsonl), so after a quota error the same command
resumes where it stopped. The snapshot is written only when every chunk has a vector.
Then load it with `python -m app.rag.load`.
"""

import argparse
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from app.core.config import get_settings
from app.rag import legifrance, snapshot, sources
from app.rag.chunking import Chunk, chunk_article, chunk_document
from app.rag.embed import EmbeddingError, GeminiEmbedder

# Resumable cache of document vectors (gitignored): a quota stop loses nothing.
BUILD_CACHE = snapshot.RAG_DIR.parents[1] / ".cache" / "embeddings.jsonl"


def bofip_part(refresh: bool) -> tuple[list[Chunk], list[list[float]] | None, dict[str, Any]]:
    """BOFiP chunks, their vectors if reused from the snapshot, and the source metadata."""
    if not refresh:
        try:
            chunks, vectors, manifest = snapshot.load()
        except snapshot.SnapshotError:
            pass
        else:
            keep = [i for i, c in enumerate(chunks) if c.source == sources.SOURCE_NAME]
            meta = next(
                (s for s in manifest.get("sources", []) if s["source"] == sources.SOURCE_NAME),
                {k: v for k, v in manifest.items() if k not in ("chunk_count", "dim", "version")},
            )
            return [chunks[i] for i in keep], [vectors[i] for i in keep], meta
    docs = sources.download()
    meta = {
        "source": sources.SOURCE_NAME,
        "publisher": "DGFiP",
        "dataset": sources.DATASET_URL,
        "licence": sources.LICENCE,
        "dataset_modified": sources.dataset_modified(),
        "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "prefixes": list(sources.PREFIXES),
        "document_count": len(docs),
    }
    return [c for d in docs for c in chunk_document(d)], None, meta


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="chunk only, no API calls")
    parser.add_argument("--refresh-bofip", action="store_true", help="download BOFiP again")
    parser.add_argument("--batch-size", type=int, default=50)
    # Free tier: 100 embedding requests per minute, and every text in a batch counts as
    # one request. 50 texts every 31 s stays under it.
    parser.add_argument("--pause", type=float, default=31.0, help="seconds between batches")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    bofip_chunks, bofip_vectors, bofip_meta = bofip_part(args.refresh_bofip)
    articles = legifrance.load()
    law_chunks = [c for a in articles for c in chunk_article(a)]
    print(
        f"BOFiP: {len(bofip_chunks)} chunks"
        f" ({'reused from the snapshot' if bofip_vectors else 'to embed'}); "
        f"Légifrance: {len(articles)} article versions, {len(law_chunks)} chunks"
    )
    to_embed = law_chunks if bofip_vectors is not None else bofip_chunks + law_chunks
    chars = sum(len(c.text_for_embedding()) for c in to_embed)
    print(f"{len(to_embed)} chunks to embed, {chars} characters")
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
        new_vectors = embedder.embed([c.text_for_embedding() for c in to_embed], "document")
    except EmbeddingError as exc:
        print(f"Embedding stopped: {str(exc)[:300]}", file=sys.stderr)
        print("Vectors so far are cached; run the same command again later.", file=sys.stderr)
        return 1

    vectors = (bofip_vectors or []) + new_vectors
    sources_meta = [bofip_meta]
    if articles:
        sources_meta.append({**legifrance.load_meta(), "chunk_count": len(law_chunks)})
    manifest = snapshot.save(
        bofip_chunks + law_chunks,
        vectors,
        {"sources": sources_meta, "embedding_model": s.gemini_embedding_model},
    )
    print(f"Snapshot written: {manifest['chunk_count']} chunks, version {manifest['version'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
