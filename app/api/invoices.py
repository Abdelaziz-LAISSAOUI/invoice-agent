"""Invoice routes: upload, list, detail, review decision, original file."""

import io
import logging
import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

import pypdfium2 as pdfium
from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.accounting.chart import load_chart
from app.api.security import limit_uploads, require_token
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.llm import LLMClient, make_llm_client
from app.ingestion.detect import UnsupportedFileError, check_readable
from app.rag.embed import Embedder, EmbeddingError, make_embedder
from app.review.models import DocumentRow, InvoiceRow
from app.review.service import ReviewError, apply_review, process_upload

logger = logging.getLogger("app.api")

router = APIRouter(prefix="/invoices", tags=["invoices"], dependencies=[Depends(require_token)])
reference_router = APIRouter(tags=["reference"], dependencies=[Depends(require_token)])

SessionDep = Annotated[Session, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_llm() -> LLMClient:
    return make_llm_client()


LLMDep = Annotated[LLMClient, Depends(get_llm)]


def get_embedder() -> Embedder | None:
    """Query embeddings for search_tax_rules. None (no tax search) if not configured."""
    try:
        return make_embedder()
    except EmbeddingError as exc:
        logger.warning("tax search disabled: %s", exc)
        return None


EmbedderDep = Annotated[Embedder | None, Depends(get_embedder)]


class InvoiceSummary(BaseModel):
    id: str
    created_at: datetime
    filename: str
    source_type: str
    status: str
    supplier_name: str | None
    number: str | None
    total_gross: Decimal | None
    review_reasons: list[str]


class AuditEventOut(BaseModel):
    timestamp: datetime
    actor: str
    action: str
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    model: str | None
    prompt_version: str | None


class InvoiceDetail(InvoiceSummary):
    document_hash: str
    extraction_method: str
    extraction_errors: list[Any]
    invoice: dict[str, Any] | None
    checks: list[Any]
    proposal: dict[str, Any] | None
    tool_calls: list[Any]
    events: list[AuditEventOut]


class ReviewRequest(BaseModel):
    action: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1, max_length=100)
    accounts: list[str] | None = Field(
        default=None, description="One account per invoice line, to correct the proposal"
    )
    comment: str | None = Field(default=None, max_length=1000)


def _summary(row: InvoiceRow) -> InvoiceSummary:
    return InvoiceSummary(
        id=row.id,
        created_at=row.created_at,
        filename=row.filename,
        source_type=row.source_type,
        status=row.status,
        supplier_name=row.supplier_name,
        number=row.number,
        total_gross=row.total_gross,
        review_reasons=(row.proposal or {}).get("review_reasons", []),
    )


def _detail(row: InvoiceRow) -> InvoiceDetail:
    return InvoiceDetail(
        **_summary(row).model_dump(),
        document_hash=row.document_hash,
        extraction_method=row.extraction_method,
        extraction_errors=row.extraction_errors,
        invoice=row.invoice,
        checks=row.checks,
        proposal=row.proposal,
        tool_calls=row.tool_calls,
        events=[
            AuditEventOut(
                timestamp=e.timestamp,
                actor=e.actor,
                action=e.action,
                before=e.before,
                after=e.after,
                model=e.model,
                prompt_version=e.prompt_version,
            )
            for e in row.events
        ],
    )


def safe_filename(name: str | None) -> str:
    """The upload's name is only a label: keep its last path part, printable characters,
    at most 255 of them. Nothing is ever written to disk under this name."""
    base = re.split(r"[\\/]", name or "")[-1]
    clean = "".join(c for c in base if c.isprintable()).strip()
    return clean[:255] or "upload"


def _get_row(session: Session, invoice_id: str) -> InvoiceRow:
    row = session.get(InvoiceRow, invoice_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "invoice not found")
    return row


@router.post(
    "",
    response_model=InvoiceDetail,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(limit_uploads)],
)
async def upload_invoice(
    file: Annotated[UploadFile, File()],
    session: SessionDep,
    settings: SettingsDep,
    llm: LLMDep,
    embedder: EmbedderDep,
) -> InvoiceDetail:
    # Read at most one byte more than the limit, so a huge upload is never held in memory.
    data = await file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large")
    try:
        check_readable(data)  # checks the content, not the declared type or the name
    except UnsupportedFileError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc
    name = safe_filename(file.filename)
    row = process_upload(session, llm, settings, name, data, embedder=embedder)
    return _detail(row)


@router.get("", response_model=list[InvoiceSummary])
def list_invoices(session: SessionDep, status_filter: str | None = None) -> list[InvoiceSummary]:
    query = select(InvoiceRow).order_by(InvoiceRow.created_at.desc())
    if status_filter:
        query = query.where(InvoiceRow.status == status_filter)
    return [_summary(r) for r in session.scalars(query)]


@router.get("/{invoice_id}", response_model=InvoiceDetail)
def get_invoice(invoice_id: str, session: SessionDep) -> InvoiceDetail:
    return _detail(_get_row(session, invoice_id))


@router.get("/{invoice_id}/file")
def get_invoice_file(invoice_id: str, session: SessionDep) -> Response:
    row = _get_row(session, invoice_id)
    document = session.get(DocumentRow, row.document_hash)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    return Response(content=document.content, media_type=document.mime_type)


@router.post("/{invoice_id}/review", response_model=InvoiceDetail)
def review_invoice(invoice_id: str, body: ReviewRequest, session: SessionDep) -> InvoiceDetail:
    row = _get_row(session, invoice_id)
    try:
        apply_review(
            session,
            row,
            reviewer=body.reviewer,
            action=body.action,
            accounts=body.accounts,
            comment=body.comment,
        )
    except ReviewError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    session.refresh(row)
    return _detail(row)


@router.get("/{invoice_id}/preview.png")
def get_invoice_preview(invoice_id: str, session: SessionDep) -> Response:
    """First page as PNG, so the UI can show any document the same way."""
    row = _get_row(session, invoice_id)
    document = session.get(DocumentRow, row.document_hash)
    if document is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not found")
    if document.mime_type != "application/pdf":
        return Response(content=document.content, media_type=document.mime_type)
    page = pdfium.PdfDocument(document.content)[0]
    image = page.render(scale=1.5).to_pil()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return Response(content=buffer.getvalue(), media_type="image/png")


class AccountOut(BaseModel):
    account: str
    label: str
    hint: str


@reference_router.get("/accounts", response_model=list[AccountOut])
def list_accounts() -> list[AccountOut]:
    """Accounts a reviewer may choose for an invoice line."""
    return [
        AccountOut(account=a.number, label=a.label, hint=a.usage_hint)
        for a in load_chart().choosable()
    ]
