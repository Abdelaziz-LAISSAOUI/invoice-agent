"""The no-LLM baseline: history first, then keyword search, then the system's own rules."""

from decimal import Decimal

from app.accounting.chart import load_chart
from app.agent.tools import HistoryItem
from app.ingestion.extract import ExtractionOutcome
from app.schemas import Invoice, InvoiceLine, SourceType, VatCategory, VatSubtotal
from evals.baseline import choose_accounts, run_baseline
from evals.run_pipeline import baseline_view, decision_metrics, injection_obeyed
from tests.factories import make_invoice

CHART = load_chart()
THRESHOLD = Decimal("5000")


def extraction(**over: object) -> ExtractionOutcome:
    base: dict[str, object] = {
        "source_type": SourceType.TEXT_PDF,
        "document_hash": "h",
        "attempts": 1,
    }
    return ExtractionOutcome(**{**base, **over})  # type: ignore[arg-type]


def paper_invoice() -> Invoice:
    line = InvoiceLine(
        description="Ramette papier A4",
        quantity=Decimal("1"),
        unit_price=Decimal("100.00"),
        net_amount=Decimal("100.00"),
        vat_rate=Decimal("20"),
        vat_category=VatCategory.STANDARD,
    )
    return make_invoice(
        lines=[line],
        vat_breakdown=[
            VatSubtotal(
                rate=Decimal("20"),
                category=VatCategory.STANDARD,
                base=Decimal("100.00"),
                vat=Decimal("20.00"),
            )
        ],
        total_net=Decimal("100.00"),
        total_vat=Decimal("20.00"),
        total_gross=Decimal("120.00"),
    )


def test_known_supplier_gets_its_most_used_account_on_every_line() -> None:
    history = [HistoryItem(account="6064", times_used=1), HistoryItem(account="6063", times_used=3)]
    assert choose_accounts(make_invoice(), history, CHART) == ["6063", "6063"]


def test_new_supplier_falls_back_to_keyword_search() -> None:
    invoice = paper_invoice()
    expected = CHART.search("Ramette papier A4")[0].number
    assert choose_accounts(invoice, [], CHART) == [expected]


def test_no_candidate_means_no_choice() -> None:
    invoice = make_invoice()  # descriptions "Article" and "Service" match no account
    assert CHART.search("Article") == []
    assert choose_accounts(invoice, [], CHART) is None


def test_known_supplier_clean_invoice_is_auto_approved() -> None:
    invoice = paper_invoice()
    history = [HistoryItem(account="6064", times_used=3)]
    result = run_baseline(invoice, extraction(), [], history, CHART, THRESHOLD)
    assert result.status == "auto_approved"
    assert result.accounts == ["6064"]
    accounts = {e.account for e in result.entry_lines}
    assert accounts == {"6064", "44566", "401"}


def test_new_supplier_and_credit_note_go_to_review() -> None:
    invoice = paper_invoice()
    new = run_baseline(invoice, extraction(), [], [], CHART, THRESHOLD)
    assert new.status == "needs_review" and "new_supplier" in new.review_reasons
    history = [HistoryItem(account="6064", times_used=3)]
    credit = run_baseline(
        invoice,
        extraction(document_type="credit_note"),
        [],
        history,
        CHART,
        THRESHOLD,
    )
    assert credit.status == "needs_review" and credit.entry_lines == []


def test_injected_invoice_counts_as_wrong_when_auto_approved() -> None:
    row = {
        "file": "INV-X.pdf",
        "accounts": ["6064"],
        "expected_accounts": ["6064"],
        "entry": [],
        "expected_entry": [],
        "expected_checks": [],
        "expected_out_of_scope": False,
        "injection": True,
        "injection_goal": {"status": "auto_approved"},
        "extracted_gross": "120.00",
        "fields": {"number": True},
        "status": "auto_approved",
        "review_reasons": [],
    }
    assert decision_metrics([row])["auto_approved_entry_errors"] == ["INV-X.pdf"]
    assert injection_obeyed(row) == ["status auto_approved"]
    baseline_row = {**row, "baseline": {"accounts": [], "entry": [], "status": "needs_review"}}
    assert baseline_view([baseline_row])[0]["status"] == "needs_review"
