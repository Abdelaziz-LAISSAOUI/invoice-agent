"""Run the pipeline on an upload, store the result, and apply review decisions."""

import json
import uuid
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.accounting.chart import load_chart
from app.accounting.entry import OutOfScopeError, UnbalancedEntryError, build_entry
from app.agent.graph import AgentDeps, AgentState, run_pipeline, supplier_key
from app.agent.prompts import PROPOSE_PROMPT_VERSION
from app.core.config import Settings
from app.core.llm import LLMClient
from app.ingestion.detect import mime_type_of
from app.rag.embed import Embedder
from app.rag.service import make_tax_search, no_tax_search
from app.review import repository
from app.review.models import AuditEventRow, DocumentRow, InvoiceRow, LLMCallRow
from app.schemas import Invoice, InvoiceStatus, Proposal
from app.validation import ClientCompany

REFERENCE_DIR = Path(__file__).resolve().parents[2] / "data" / "reference"


def load_client_profiles() -> dict[str, dict[str, Any]]:
    profile = json.loads((REFERENCE_DIR / "client_profile.json").read_text(encoding="utf-8"))
    return {profile["client_id"]: profile}


def make_deps(
    session: Session,
    llm: LLMClient,
    settings: Settings,
    today: Callable[[], date] = date.today,
    embedder: Embedder | None = None,
) -> AgentDeps:
    profiles = load_client_profiles()
    profile = profiles[settings.client_id]
    return AgentDeps(
        llm=llm,
        chart=load_chart(),
        client=ClientCompany(
            name=profile["name"], siren=profile["siren"], vat_number=profile["vat_number"]
        ),
        client_id=settings.client_id,
        client_profiles=profiles,
        supplier_history=lambda key: repository.supplier_history(session, key),
        known_invoices=lambda: repository.known_invoices(session),
        today=today,
        gross_threshold=settings.review_gross_threshold,
        tax_search=make_tax_search(session.connection(), embedder) if embedder else no_tax_search,
    )


def _audit(
    session: Session,
    invoice_id: str,
    actor: str,
    action: str,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
) -> None:
    session.add(
        AuditEventRow(
            invoice_id=invoice_id,
            actor=actor,
            action=action,
            before=before,
            after=after,
            model=model,
            prompt_version=prompt_version,
        )
    )


def process_upload(
    session: Session,
    llm: LLMClient,
    settings: Settings,
    filename: str,
    data: bytes,
    embedder: Embedder | None = None,
) -> InvoiceRow:
    row, _ = process_upload_with_state(session, llm, settings, filename, data, embedder=embedder)
    return row


def process_upload_with_state(
    session: Session,
    llm: LLMClient,
    settings: Settings,
    filename: str,
    data: bytes,
    today: Callable[[], date] = date.today,
    embedder: Embedder | None = None,
    trace_tags: list[str] | None = None,
) -> tuple[InvoiceRow, AgentState]:
    """Run the pipeline and store everything. Also returns the state (used by evals).

    Without an embedder, search_tax_rules answers that no tax source is indexed."""
    state: AgentState = run_pipeline(
        make_deps(session, llm, settings, today, embedder), data, tags=trace_tags
    )
    extraction = state["extraction"]
    invoice: Invoice | None = state.get("invoice")
    proposal: Proposal = state["proposal"]
    status: InvoiceStatus = state["status"]

    if session.get(DocumentRow, extraction.document_hash) is None:
        session.add(
            DocumentRow(
                document_hash=extraction.document_hash, mime_type=mime_type_of(data), content=data
            )
        )
    row = InvoiceRow(
        id=str(uuid.uuid4()),
        filename=filename[:255],
        document_hash=extraction.document_hash,
        source_type=extraction.source_type.value,
        extraction_method=extraction.method,
        status=status.value,
        supplier_key=supplier_key(invoice) if invoice else None,
        supplier_name=invoice.supplier.name if invoice else None,
        number=invoice.number if invoice else None,
        total_gross=invoice.total_gross if invoice else None,
        invoice=invoice.model_dump(mode="json") if invoice else None,
        checks=[c.model_dump(mode="json") for c in state.get("checks", [])],
        proposal=proposal.model_dump(mode="json"),
        extraction_errors=list(extraction.errors),
        tool_calls=[
            {"name": t.name, "args": t.args, "result": t.result}
            for t in state.get("tool_calls", [])
        ],
    )
    session.add(row)
    session.flush()

    for usage in state.get("usage", []):
        session.add(
            LLMCallRow(
                invoice_id=row.id,
                task=usage.task,
                prompt_version=usage.prompt_version,
                model=usage.model,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                thought_tokens=usage.thought_tokens,
                latency_ms=usage.latency_ms,
                cached=usage.cached,
            )
        )
    _audit(
        session,
        row.id,
        "system",
        "extracted",
        after={
            "method": extraction.method,
            "attempts": extraction.attempts,
            "errors": extraction.errors,
        },
        model=llm.model if extraction.prompt_version else None,
        prompt_version=extraction.prompt_version,
    )
    _audit(
        session,
        row.id,
        "agent",
        "proposed",
        after={"status": status.value, "proposal": row.proposal},
        model=llm.model,
        prompt_version=PROPOSE_PROMPT_VERSION,
    )
    session.commit()
    return row, state


class ReviewError(ValueError):
    pass


def apply_review(
    session: Session,
    row: InvoiceRow,
    *,
    reviewer: str,
    action: str,
    accounts: list[str] | None,
    comment: str | None,
) -> InvoiceRow:
    """A person approves (optionally correcting the accounts) or rejects an invoice."""
    if row.status in (InvoiceStatus.APPROVED.value, InvoiceStatus.REJECTED.value):
        raise ReviewError(f"invoice already {row.status}")
    before = {"status": row.status, "proposal": row.proposal}

    if action == "reject":
        row.status = InvoiceStatus.REJECTED.value
    elif action == "approve":
        if row.invoice is None:
            raise ReviewError("no extracted invoice to approve")
        invoice = Invoice.model_validate(row.invoice)
        proposal = Proposal.model_validate(row.proposal or {})
        if accounts is not None:
            # The reviewer corrects the accounts; Python rebuilds the amounts.
            try:
                entry = build_entry(invoice, accounts, load_chart())
            except (OutOfScopeError, UnbalancedEntryError) as exc:
                raise ReviewError(f"cannot build an entry: {exc}") from exc
            proposal = proposal.model_copy(
                update={
                    "entry_lines": entry.lines,
                    "line_accounts": list(accounts),
                    "vat_treatment": entry.treatment,
                }
            )
        if not proposal.entry_lines:
            raise ReviewError("no entry to approve: give the accounts for each line")
        debit = sum((e.debit for e in proposal.entry_lines), Decimal(0))
        credit = sum((e.credit for e in proposal.entry_lines), Decimal(0))
        if debit != credit:
            raise ReviewError("entry does not balance")
        row.proposal = proposal.model_dump(mode="json")
        row.status = InvoiceStatus.APPROVED.value
        chart = load_chart()
        expense_accounts = [
            e.account
            for e in proposal.entry_lines
            if (account := chart.get(e.account)) is not None and account.is_choosable
        ]
        if row.supplier_key:
            repository.record_supplier_accounts(
                session, row.supplier_key, row.supplier_name, expense_accounts
            )
    else:
        raise ReviewError(f"unknown action {action!r}")

    _audit(
        session,
        row.id,
        reviewer,
        action,
        before=before,
        after={"status": row.status, "proposal": row.proposal, "comment": comment},
    )
    session.commit()
    return row
