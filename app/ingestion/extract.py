"""Turn an uploaded file into an `Invoice`, by the right method for its type."""

import hashlib
from dataclasses import dataclass, field

from app.core.llm import FilePart, LLMClient, LLMError, Usage
from app.ingestion.detect import detect_source_type, mime_type_of, pdf_text
from app.ingestion.extraction_schema import ConversionError, ExtractedInvoice, to_invoice
from app.ingestion.facturx import FacturXError, read_facturx
from app.ingestion.prompts import (
    EXTRACTION_PROMPT_VERSION,
    EXTRACTION_SYSTEM,
    EXTRACTION_USER_FILE,
    EXTRACTION_USER_TEXT,
)
from app.ingestion.screening import invoice_text, suspicious_phrases
from app.schemas import Invoice, SourceType

MAX_ATTEMPTS = 2  # one retry on schema failure (CLAUDE.md section 7)


@dataclass
class ExtractionOutcome:
    source_type: SourceType
    document_hash: str
    invoice: Invoice | None = None
    method: str = ""
    attempts: int = 0
    errors: list[str] = field(default_factory=list)
    usage: list[Usage] = field(default_factory=list)
    document_type: str = "invoice"
    contains_instructions: bool = False  # the model's flag
    # Found by the deterministic screen (app/ingestion/screening.py), whatever the model says.
    suspicious_phrases: list[str] = field(default_factory=list)
    prompt_version: str | None = None


def extract_invoice(data: bytes, llm: LLMClient) -> ExtractionOutcome:
    document_hash = hashlib.sha256(data).hexdigest()
    source_type = detect_source_type(data)
    outcome = ExtractionOutcome(source_type=source_type, document_hash=document_hash)

    if source_type == SourceType.FACTURX:
        outcome.method = "facturx-xml"
        outcome.attempts = 1
        try:
            outcome.invoice = read_facturx(data)
        except FacturXError as exc:
            outcome.errors.append(str(exc))
        else:
            # No model reads a Factur-X, but its text fields reach the account prompt.
            outcome.suspicious_phrases = suspicious_phrases(invoice_text(outcome.invoice))
        return outcome

    if source_type == SourceType.TEXT_PDF:
        outcome.method = "pdfplumber+llm"
        text = pdf_text(data)
        outcome.suspicious_phrases = suspicious_phrases(text)
        parts: list[str | FilePart] = [EXTRACTION_USER_TEXT.format(text=text)]
    else:
        outcome.method = "vision-llm"
        parts = [FilePart(data=data, mime_type=mime_type_of(data)), EXTRACTION_USER_FILE]

    outcome.prompt_version = EXTRACTION_PROMPT_VERSION
    for attempt in range(1, MAX_ATTEMPTS + 1):
        outcome.attempts = attempt
        try:
            result = llm.generate(
                task=f"extract-{source_type.value}",
                # The attempt number is part of the request, so a retry is not served
                # the same cached (bad) answer.
                prompt_version=f"{EXTRACTION_PROMPT_VERSION}#attempt{attempt}",
                system=EXTRACTION_SYSTEM
                + (
                    ""
                    if attempt == 1
                    else "\nYour previous answer was invalid. Follow the rules exactly."
                ),
                parts=parts,
                schema=ExtractedInvoice,
            )
            outcome.usage += result.usage
            extracted = result.value
            invoice = to_invoice(extracted)
        except (LLMError, ConversionError) as exc:
            outcome.errors.append(f"attempt {attempt}: {exc}")
            continue
        outcome.invoice = invoice.model_copy(
            update={"source_type": source_type, "document_hash": document_hash}
        )
        outcome.document_type = extracted.document_type
        outcome.contains_instructions = extracted.contains_instructions
        return outcome
    return outcome
