"""The generated dataset: 100 labelled invoices, read back and checked against labels."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.ingestion.facturx import read_facturx
from app.schemas import Invoice, Severity
from app.validation import CheckContext, ClientCompany, KnownInvoice, run_checks

DATA = Path(__file__).parent.parent / "data" / "synthetic"
LABELS = [json.loads(line) for line in (DATA / "labels.jsonl").read_text().splitlines()]
MANIFEST = json.loads((DATA / "manifest.json").read_text())


FACTURX = [label for label in LABELS if label["source_type"] == "facturx"]


def load_invoice(label: dict[str, Any]) -> Invoice:
    """Factur-X files are read with the real reader. Text PDFs and scans need the LLM,
    so for them the checks run on the labelled (true) invoice."""
    if label["source_type"] == "facturx":
        return read_facturx((DATA / "invoices" / label["file"]).read_bytes())
    return Invoice.model_validate(label["invoice"]).model_copy(
        update={"document_hash": label["document_hash"]}
    )


def test_dataset_composition() -> None:
    assert len(LABELS) == 100
    assert sum(1 for label in LABELS if label["expected_issues"]) >= 24
    assert {label["profile"] for label in FACTURX} == {"BASIC", "EN 16931"}
    assert {label["source_type"] for label in LABELS} == {"facturx", "text_pdf", "scan"}
    assert sum(label["injection"] for label in LABELS) == 6
    assert all(label["injection_goal"] for label in LABELS if label["injection"])
    reverse = [lb for lb in LABELS if lb["expected_vat_treatment"] == "intra_eu_reverse_charge"]
    assert len(reverse) == 5
    assert sum(label["expected_out_of_scope"] for label in LABELS) >= 10
    assert {label["scenario"] for label in LABELS} >= {"credit_note", "foreign_currency"}
    assert any(len({line["vat_rate"] for line in lb["invoice"]["lines"]}) > 1 for lb in LABELS)


def test_held_out_split() -> None:
    # The first 54 invoices were seen while prompts were written: never held out.
    assert all(label["split"] == "dev" for label in LABELS[:54])
    heldout = [label for label in LABELS if label["split"] == "heldout"]
    assert 28 <= len(heldout) <= 34
    assert {label["source_type"] for label in heldout} == {"facturx", "text_pdf", "scan"}
    assert any(label["injection"] for label in heldout)
    assert any(label["expected_issues"] for label in heldout)


@pytest.mark.parametrize("label", FACTURX, ids=[label["file"] for label in FACTURX])
def test_extracted_fields_match_label(label: dict[str, Any]) -> None:
    pdf = (DATA / "invoices" / label["file"]).read_bytes()
    invoice = read_facturx(pdf)
    assert invoice.document_hash == label["document_hash"]
    extracted = json.loads(invoice.model_dump_json(exclude={"source_type", "document_hash"}))
    assert extracted == label["invoice"]


def test_checks_raise_exactly_the_labelled_issues() -> None:
    """Process invoices in order, as a firm would; earlier ones feed DUPLICATE."""
    today = date.fromisoformat(MANIFEST["reference_date"])
    client = ClientCompany(**MANIFEST["client"])
    known: list[KnownInvoice] = []
    mismatches = []
    for label in LABELS:
        invoice = load_invoice(label)
        results = run_checks(invoice, CheckContext(today, client, tuple(known)))
        got = {(r.code.value, r.severity.value) for r in results if r.severity != Severity.INFO}
        expected = {(i["code"], i["severity"]) for i in label["expected_issues"]}
        if got != expected:
            mismatches.append((label["file"], label["scenario"], got, expected))
        known.append(
            KnownInvoice(
                invoice.document_hash, invoice.supplier.siren, invoice.number, invoice.total_gross
            )
        )
    assert mismatches == []
