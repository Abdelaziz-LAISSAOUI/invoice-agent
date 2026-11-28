"""Invoices, documents, audit events, supplier history and LLM calls.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("document_hash", sa.String(64), primary_key=True),
        sa.Column("mime_type", sa.String(50), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
    )
    op.create_table(
        "invoices",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("document_hash", sa.String(64), nullable=False),
        sa.Column("source_type", sa.String(20), nullable=False),
        sa.Column("extraction_method", sa.String(50), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("supplier_key", sa.String(32), nullable=True),
        sa.Column("supplier_name", sa.String(255), nullable=True),
        sa.Column("number", sa.String(100), nullable=True),
        sa.Column("total_gross", sa.Numeric(14, 2), nullable=True),
        sa.Column("invoice", sa.JSON(), nullable=True),
        sa.Column("checks", sa.JSON(), nullable=False),
        sa.Column("proposal", sa.JSON(), nullable=True),
        sa.Column("extraction_errors", sa.JSON(), nullable=False),
        sa.Column("tool_calls", sa.JSON(), nullable=False),
    )
    op.create_index("ix_invoices_document_hash", "invoices", ["document_hash"])
    op.create_index("ix_invoices_status", "invoices", ["status"])
    op.create_index("ix_invoices_supplier_key", "invoices", ["supplier_key"])
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("invoice_id", sa.String(36), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("timestamp", sa.DateTime(), nullable=False),
        sa.Column("actor", sa.String(100), nullable=False),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("before", sa.JSON(), nullable=True),
        sa.Column("after", sa.JSON(), nullable=True),
        sa.Column("model", sa.String(100), nullable=True),
        sa.Column("prompt_version", sa.String(100), nullable=True),
    )
    op.create_index("ix_audit_events_invoice_id", "audit_events", ["invoice_id"])
    op.create_table(
        "supplier_accounts",
        sa.Column("supplier_key", sa.String(32), primary_key=True),
        sa.Column("account", sa.String(10), primary_key=True),
        sa.Column("supplier_name", sa.String(255), nullable=True),
        sa.Column("times_used", sa.Integer(), nullable=False),
        sa.Column("last_used", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("invoice_id", sa.String(36), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("timestamp", sa.DateTime(), nullable=False),
        sa.Column("task", sa.String(50), nullable=False),
        sa.Column("prompt_version", sa.String(100), nullable=False),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("thought_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("cached", sa.Boolean(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
    )
    op.create_index("ix_llm_calls_invoice_id", "llm_calls", ["invoice_id"])


def downgrade() -> None:
    op.drop_table("llm_calls")
    op.drop_table("supplier_accounts")
    op.drop_table("audit_events")
    op.drop_table("invoices")
    op.drop_table("documents")
