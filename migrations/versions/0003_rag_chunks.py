"""Search index for tax sources: chunks with French full-text and vector columns.

PostgreSQL only (pgvector and tsvector); unit tests run migrations on SQLite, where this
revision does nothing. Plain SQL rather than ORM models, because the ORM models are
shared with SQLite (see app/rag/store.py).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-29
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Must match settings.gemini_embedding_dim (decisions M3-3).
DIM = 768


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        f"""
        CREATE TABLE rag_chunks (
            chunk_id text PRIMARY KEY,
            source text NOT NULL,
            document_id text NOT NULL,
            title text NOT NULL,
            section_path jsonb NOT NULL,
            paragraph text,
            publication_date date NOT NULL,
            url text NOT NULL,
            context text NOT NULL,
            body text NOT NULL,
            tsv tsvector GENERATED ALWAYS AS (
                setweight(to_tsvector('french', context), 'B')
                || setweight(to_tsvector('french', body), 'A')
            ) STORED,
            embedding vector({DIM}) NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX rag_chunks_tsv ON rag_chunks USING gin (tsv)")
    op.execute("CREATE INDEX rag_chunks_document ON rag_chunks (document_id)")
    op.execute("CREATE TABLE rag_meta (key text PRIMARY KEY, value text NOT NULL)")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP TABLE IF EXISTS rag_meta")
    op.execute("DROP TABLE IF EXISTS rag_chunks")
