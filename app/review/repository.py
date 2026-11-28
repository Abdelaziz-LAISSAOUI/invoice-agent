"""Database reads and writes used by the pipeline and the review API."""

from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.tools import HistoryItem
from app.review.models import InvoiceRow, SupplierAccountRow, utcnow
from app.validation import KnownInvoice
from app.validation.identifiers import normalize_identifier


def supplier_history(session: Session, key: str) -> list[HistoryItem]:
    rows = session.scalars(
        select(SupplierAccountRow)
        .where(SupplierAccountRow.supplier_key == normalize_identifier(key))
        .order_by(SupplierAccountRow.times_used.desc())
    )
    return [HistoryItem(account=r.account, times_used=r.times_used) for r in rows]


def record_supplier_accounts(
    session: Session, key: str, name: str | None, accounts: Sequence[str]
) -> None:
    """Called when a person approves an invoice: these accounts become history."""
    key = normalize_identifier(key)
    for account in set(accounts):
        row = session.get(SupplierAccountRow, (key, account))
        if row is None:
            row = SupplierAccountRow(
                supplier_key=key, account=account, supplier_name=name, times_used=0
            )
            session.add(row)
        row.times_used += 1
        row.last_used = utcnow()


def known_invoices(session: Session) -> list[KnownInvoice]:
    """Invoices already processed, except rejected ones (a rejected file may be resent)."""
    rows = session.scalars(select(InvoiceRow).where(InvoiceRow.status != "rejected"))
    return [
        KnownInvoice(
            document_hash=r.document_hash,
            supplier_siren=r.supplier_key,
            number=r.number,
            total_gross=Decimal(r.total_gross) if r.total_gross is not None else None,
        )
        for r in rows
    ]
