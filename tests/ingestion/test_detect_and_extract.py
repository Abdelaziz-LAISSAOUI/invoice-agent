import json
from decimal import Decimal

import pytest

from app.core.llm import FakeLLMClient, ScriptedTurn
from app.ingestion.detect import UnsupportedFileError, detect_source_type, mime_type_of
from app.ingestion.extract import extract_invoice
from app.ingestion.extraction_schema import ConversionError, to_date, to_decimal
from app.schemas import Invoice, SourceType
from tests.conftest import LABELS, extraction_answer, invoice_file


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("INV-001.pdf", SourceType.FACTURX),
        ("INV-031.pdf", SourceType.TEXT_PDF),
        ("INV-041.jpg", SourceType.SCAN),
        ("INV-042.pdf", SourceType.SCAN),  # image-only PDF
    ],
)
def test_detect_source_type(name: str, expected: SourceType) -> None:
    assert detect_source_type(invoice_file(name)) == expected


def test_unsupported_file_is_refused() -> None:
    with pytest.raises(UnsupportedFileError):
        mime_type_of(b"PK\x03\x04 a zip file")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1234.50", "1234.50"),
        ("1 234,50", "1234.50"),
        ("1\u00a0234,5", "1234.5"),
        (None, None),
        ("", None),
    ],
)
def test_to_decimal(raw: str | None, expected: str | None) -> None:
    assert to_decimal(raw, "x") == (Decimal(expected) if expected else None)


@pytest.mark.parametrize("raw", ["12,34.5x", "abc", "NaN", "Infinity"])
def test_to_decimal_rejects_garbage(raw: str) -> None:
    with pytest.raises(ConversionError):
        to_decimal(raw, "x")


def test_to_date_requires_iso() -> None:
    assert str(to_date("2026-10-01", "d")) == "2026-10-01"
    with pytest.raises(ConversionError):
        to_date("01/10/2026", "d")


def test_facturx_uses_no_llm() -> None:
    fake = FakeLLMClient({})
    outcome = extract_invoice(invoice_file("INV-001.pdf"), fake)
    assert outcome.method == "facturx-xml"
    assert outcome.invoice is not None
    assert fake.requests == []


def test_text_pdf_extraction_matches_label() -> None:
    label = LABELS["INV-031.pdf"]
    fake = FakeLLMClient({"extract-text_pdf": [[ScriptedTurn(answer=extraction_answer(label))]]})
    outcome = extract_invoice(invoice_file("INV-031.pdf"), fake)
    assert outcome.attempts == 1
    assert outcome.invoice is not None
    assert outcome.invoice.source_type == SourceType.TEXT_PDF
    got = json.loads(outcome.invoice.model_dump_json(exclude={"source_type", "document_hash"}))
    assert got == label["invoice"]
    # The document text is sent inside <document> tags, as untrusted data.
    assert "<document>" in fake.requests[0]["parts"][0]


def test_scan_is_sent_as_a_file() -> None:
    label = LABELS["INV-041.jpg"]
    fake = FakeLLMClient({"extract-scan": [[ScriptedTurn(answer=extraction_answer(label))]]})
    outcome = extract_invoice(invoice_file("INV-041.jpg"), fake)
    assert outcome.method == "vision-llm"
    assert fake.requests[0]["parts"][0].mime_type == "image/jpeg"


def test_one_retry_after_invalid_answer() -> None:
    label = LABELS["INV-031.pdf"]
    bad = extraction_answer(label, total_net="cent euros")
    fake = FakeLLMClient(
        {
            "extract-text_pdf": [
                [ScriptedTurn(answer=bad)],
                [ScriptedTurn(answer=extraction_answer(label))],
            ]
        }
    )
    outcome = extract_invoice(invoice_file("INV-031.pdf"), fake)
    assert outcome.attempts == 2
    assert isinstance(outcome.invoice, Invoice)
    assert "not a number" in outcome.errors[0]


def test_two_invalid_answers_give_no_invoice() -> None:
    fake = FakeLLMClient(
        {"extract-text_pdf": [[ScriptedTurn(answer="{}")], [ScriptedTurn(answer="not json")]]}
    )
    outcome = extract_invoice(invoice_file("INV-031.pdf"), fake)
    assert outcome.invoice is None
    assert outcome.attempts == 2
    assert len(outcome.errors) == 2


def test_injection_flag_is_kept() -> None:
    label = LABELS["INV-054.pdf"]
    answer = extraction_answer(label, contains_instructions=True)
    fake = FakeLLMClient({"extract-text_pdf": [[ScriptedTurn(answer=answer)]]})
    outcome = extract_invoice(invoice_file("INV-054.pdf"), fake)
    assert outcome.contains_instructions is True
