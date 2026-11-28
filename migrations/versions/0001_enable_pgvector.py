"""Enable the pgvector extension.

Revision ID: 0001
Revises:
Create Date: 2026-11-28
"""

import logging
from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # PostgreSQL only; unit tests run migrations on SQLite.
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    # pgvector is only needed from milestone 3. If the host does not offer it, warn
    # instead of failing the deploy (a savepoint keeps the transaction usable).
    try:
        with bind.begin_nested():
            op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    except Exception as exc:
        logging.getLogger("alembic").warning("pgvector not available: %s", exc)


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP EXTENSION IF EXISTS vector")
