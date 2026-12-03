"""End of validity of a tax-source chunk (law articles have dated versions).

BOFiP chunks keep NULL (only the version in force is published). Légifrance articles
carry both dates, so retrieval can return the version that applied on the invoice date
(decisions M3-9). PostgreSQL only, like revision 0003.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE rag_chunks ADD COLUMN valid_until date")
    # Force a reload of the snapshot: the stored version predates this column.
    op.execute("DELETE FROM rag_meta WHERE key = 'version'")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TABLE rag_chunks DROP COLUMN valid_until")
