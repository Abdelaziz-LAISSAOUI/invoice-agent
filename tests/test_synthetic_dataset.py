"""The generated dataset: 30 labelled invoices, read back and checked against labels."""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.ingestion.facturx import read_facturx
from app.schemas import Severity
from app.validation import CheckContext, ClientCompany, KnownInvoice, run_checks

DATA = Path(__file__).parent.parent / "data" / "synthetic"
LABELS = [json.loads(line) for line in (DATA / "labels.jsonl").read_text().splitlines()]
MANIFEST = json.loads((DATA / "manifest.json").read_text())


def test_dataset_has_30_invoices_with_errors_and_both_profiles() -> None:
    assert len(LABELS) == 30
    assert sum(1 for label in LABELS if label["expected_issues"]) >= 10
    assert {label["profile"] for label in LABELS} == {"BASIC", "EN 16931"}


@pytest.mark.parametrize("label", LABELS, ids=[label["file"] for label in LABELS])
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
        invoice = read_facturx((DATA / "invoices" / label["file"]).read_bytes())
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
