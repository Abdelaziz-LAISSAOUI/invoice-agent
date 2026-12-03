"""The search index in PostgreSQL, and hybrid retrieval (CLAUDE.md section 11).

Table `rag_chunks` (migration 0003) holds each chunk with two search columns:
- `tsv`: French full-text vector, computed by PostgreSQL (`to_tsvector('french', ...)`),
  headings and title weighted B, the paragraph itself weighted A;
- `embedding`: the chunk's vector (pgvector, cosine distance).

`search` runs both, then fuses the two rankings with reciprocal rank fusion (RRF): each
chunk scores sum(1 / (60 + rank)) over the lists it appears in. RRF needs no tuning and
no score calibration between a text rank and a cosine distance, which is why it is the
usual first choice. Reranking is added only if the evaluation shows it helps.

Law articles (Légifrance) have dated versions, and both the version in force and the
next one are indexed (CGI until 2026, CIBS from 2027). With `as_of`, search skips a chunk
whose version had ended by that date, and a law article whose version starts after it:
its predecessor is indexed. BOFiP keeps only the version in force, so a newer BOFiP
version is returned and flagged instead (decisions M3-9, open question 17).

There is no approximate (HNSW) vector index: with a few thousand rows an exact scan
takes milliseconds and never misses a neighbour.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from sqlalchemy import Connection, Engine, text

from app.rag.chunking import Chunk
from app.rag.embed import Embedder

RRF_K = 60
# Chosen by the evaluation on the dev split (decisions M3-8): full text added nothing.
DEFAULT_MODE = "vector"

_COLUMNS = (
    "chunk_id, source, document_id, title, section_path, paragraph, publication_date, "
    "valid_until, url"
)
LEGIFRANCE = "Légifrance"


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float
    text_rank: int | None  # 1-based rank in the full-text list, None if absent
    vector_rank: int | None

    def in_force_at(self, as_of: date) -> bool:
        """This version of the text applied on that date."""
        return in_force(self.chunk.publication_date, self.chunk.valid_until, as_of)


def in_force(start: date, end: date | None, as_of: date) -> bool:
    return start <= as_of and (end is None or as_of < end)


def date_filter(as_of: date | None) -> tuple[str, dict[str, object]]:
    """SQL condition and parameters for the versions retrievable on `as_of` (see above)."""
    if as_of is None:
        return "TRUE", {}
    return (
        "(valid_until IS NULL OR valid_until > :as_of) "
        "AND (source <> :legifrance OR publication_date <= :as_of)",
        {"as_of": as_of, "legifrance": LEGIFRANCE},
    )


def vector_literal(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


def indexed_version(conn: Connection) -> str | None:
    value = conn.execute(text("SELECT value FROM rag_meta WHERE key = 'version'")).scalar()
    return str(value) if value is not None else None


def load_index(
    engine: Engine,
    chunks: Sequence[Chunk],
    vectors: Sequence[Sequence[float]],
    version: str,
    batch: int = 200,
) -> bool:
    """Replace the index with this snapshot, unless it is already loaded. True if loaded."""
    with engine.begin() as conn:
        if indexed_version(conn) == version:
            return False
        conn.execute(text("DELETE FROM rag_chunks"))
        rows = [
            {
                "chunk_id": c.chunk_id,
                "source": c.source,
                "document_id": c.document_id,
                "title": c.title,
                "section_path": json.dumps(c.section_path, ensure_ascii=False),
                "paragraph": c.paragraph,
                "publication_date": c.publication_date,
                "valid_until": c.valid_until,
                "url": c.url,
                "context": " ".join([c.title, *c.section_path]),
                "body": c.text,
                "embedding": vector_literal(v),
            }
            for c, v in zip(chunks, vectors, strict=True)
        ]
        insert = text(
            f"INSERT INTO rag_chunks ({_COLUMNS}, context, body, embedding) VALUES "
            "(:chunk_id, :source, :document_id, :title, CAST(:section_path AS jsonb), "
            ":paragraph, :publication_date, :valid_until, :url, :context, :body, "
            "CAST(:embedding AS vector))"
        )
        for start in range(0, len(rows), batch):
            conn.execute(insert, rows[start : start + batch])
        conn.execute(
            text(
                "INSERT INTO rag_meta (key, value) VALUES ('version', :v) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value"
            ),
            {"v": version},
        )
    return True


def text_search(conn: Connection, query: str, limit: int, as_of: date | None = None) -> list[str]:
    """Chunk ids by French full-text rank. Words are OR-ed: a question rarely contains
    every word of the passage that answers it, so AND would often return nothing.

    Ranked with ts_rank normalised by log(length) (flag 1): without it, long passages
    matching many common words ("TVA", "taxe") outrank the answer (decisions M3-8)."""
    condition, params = date_filter(as_of)
    rows = conn.execute(
        text(
            "WITH q AS (SELECT to_tsquery('french', "
            "  replace(plainto_tsquery('french', :q)::text, ' & ', ' | ')) AS query) "
            f"SELECT chunk_id FROM rag_chunks, q WHERE tsv @@ q.query AND {condition} "
            "ORDER BY ts_rank(tsv, q.query, 1) DESC, chunk_id LIMIT :limit"
        ),
        {"q": query, "limit": limit, **params},
    )
    return [r[0] for r in rows]


def vector_search(
    conn: Connection, vector: Sequence[float], limit: int, as_of: date | None = None
) -> list[str]:
    condition, params = date_filter(as_of)
    rows = conn.execute(
        text(
            f"SELECT chunk_id FROM rag_chunks WHERE {condition} "
            "ORDER BY embedding <=> CAST(:v AS vector), chunk_id LIMIT :limit"
        ),
        {"v": vector_literal(vector), "limit": limit, **params},
    )
    return [r[0] for r in rows]


def rrf(rankings: Sequence[Sequence[str]], k: int = RRF_K) -> list[tuple[str, float]]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))


def fetch_chunks(conn: Connection, ids: Sequence[str]) -> dict[str, Chunk]:
    if not ids:
        return {}
    rows = conn.execute(
        text(f"SELECT {_COLUMNS}, body FROM rag_chunks WHERE chunk_id = ANY(:ids)"),
        {"ids": list(ids)},
    ).mappings()
    out = {}
    for r in rows:
        section_path = r["section_path"]
        out[r["chunk_id"]] = Chunk(
            chunk_id=r["chunk_id"],
            source=r["source"],
            document_id=r["document_id"],
            title=r["title"],
            section_path=json.loads(section_path)
            if isinstance(section_path, str)
            else section_path,
            paragraph=r["paragraph"],
            publication_date=r["publication_date"],
            valid_until=r["valid_until"],
            url=r["url"],
            text=r["body"],
        )
    return out


def search(
    conn: Connection,
    embedder: Embedder,
    query: str,
    k: int = 5,
    mode: str = DEFAULT_MODE,
    pool: int = 30,
    as_of: date | None = None,
) -> list[Hit]:
    """Top k chunks for a query, among the versions retrievable on `as_of` (all if None).
    `mode` is "vector" (default), "text" or "hybrid"; the last two are kept as measured
    baselines (evals/run_rag.py)."""
    by_text = text_search(conn, query, pool, as_of) if mode in ("hybrid", "text") else []
    by_vector = (
        vector_search(conn, embedder.embed([query], "query")[0], pool, as_of)
        if mode in ("hybrid", "vector")
        else []
    )
    fused = rrf([r for r in (by_text, by_vector) if r])[:k]
    chunks = fetch_chunks(conn, [cid for cid, _ in fused])
    text_rank = {cid: i for i, cid in enumerate(by_text, start=1)}
    vector_rank = {cid: i for i, cid in enumerate(by_vector, start=1)}
    return [
        Hit(chunks[cid], score, text_rank.get(cid), vector_rank.get(cid))
        for cid, score in fused
        if cid in chunks
    ]
