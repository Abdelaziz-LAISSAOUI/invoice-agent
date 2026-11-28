"""Database tables (SQLAlchemy 2). Generic JSON/Numeric types: PostgreSQL in Docker,
SQLite in unit tests."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, ForeignKey, LargeBinary, Numeric, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class DocumentRow(Base):
    """The uploaded file, kept for the reviewer's preview. Synthetic data only."""

    __tablename__ = "documents"

    document_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    mime_type: Mapped[str] = mapped_column(String(50))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class InvoiceRow(Base):
    __tablename__ = "invoices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    filename: Mapped[str] = mapped_column(String(255))
    document_hash: Mapped[str] = mapped_column(String(64), index=True)
    source_type: Mapped[str] = mapped_column(String(20))
    extraction_method: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), index=True)

    # Columns used by the DUPLICATE check and the list view.
    supplier_key: Mapped[str | None] = mapped_column(String(32), index=True)
    supplier_name: Mapped[str | None] = mapped_column(String(255))
    number: Mapped[str | None] = mapped_column(String(100))
    total_gross: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))

    invoice: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    checks: Mapped[list[Any]] = mapped_column(JSON, default=list)
    proposal: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    extraction_errors: Mapped[list[Any]] = mapped_column(JSON, default=list)
    tool_calls: Mapped[list[Any]] = mapped_column(JSON, default=list)

    events: Mapped[list["AuditEventRow"]] = relationship(
        back_populates="invoice", order_by="AuditEventRow.id"
    )


class AuditEventRow(Base):
    """Append-only log of every decision (CLAUDE.md section 6, AuditEvent)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    timestamp: Mapped[datetime] = mapped_column(default=utcnow)
    actor: Mapped[str] = mapped_column(String(100))
    action: Mapped[str] = mapped_column(String(50))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    model: Mapped[str | None] = mapped_column(String(100))
    prompt_version: Mapped[str | None] = mapped_column(String(100))

    invoice: Mapped[InvoiceRow] = relationship(back_populates="events")


class SupplierAccountRow(Base):
    """Accounts approved for a supplier in the past (source of get_supplier_history)."""

    __tablename__ = "supplier_accounts"

    supplier_key: Mapped[str] = mapped_column(String(32), primary_key=True)  # SIREN or VAT no.
    account: Mapped[str] = mapped_column(String(10), primary_key=True)
    supplier_name: Mapped[str | None] = mapped_column(String(255))
    times_used: Mapped[int] = mapped_column(default=0)
    last_used: Mapped[datetime] = mapped_column(default=utcnow)


class LLMCallRow(Base):
    """Tokens, latency and prompt version of every model call (CLAUDE.md section 3)."""

    __tablename__ = "llm_calls"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    invoice_id: Mapped[str] = mapped_column(ForeignKey("invoices.id"), index=True)
    timestamp: Mapped[datetime] = mapped_column(default=utcnow)
    task: Mapped[str] = mapped_column(String(50))
    prompt_version: Mapped[str] = mapped_column(String(100))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int]
    output_tokens: Mapped[int]
    thought_tokens: Mapped[int]
    latency_ms: Mapped[int]
    cached: Mapped[bool]
    note: Mapped[str | None] = mapped_column(Text)
