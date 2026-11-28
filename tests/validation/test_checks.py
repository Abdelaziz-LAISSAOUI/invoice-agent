"""Each check has at least one passing and one failing test (milestone 1 requirement)."""

from datetime import date
from decimal import Decimal

from app.schemas import CheckCode, CheckResult, InvoiceLine, Party, Severity, VatCategory
from app.validation import KnownInvoice, run_checks
from app.validation.checks import (
    check_buyer,
    check_dates,
    check_duplicate,
    check_mandatory,
    check_siren,
    check_totals,
    check_vat_calc,
    check_vat_number,
    check_vat_rate,
    expected_vat_by_rate,
)
from app.validation.identifiers import french_vat_number
from tests.factories import CLIENT_SIREN, SUPPLIER_SIREN, make_context, make_invoice


def problems(results: list[CheckResult]) -> list[tuple[CheckCode, Severity]]:
    return [(r.code, r.severity) for r in results if r.severity != Severity.INFO]


def supplier(**overrides: object) -> Party:
    return make_invoice().supplier.model_copy(update=overrides)


def line(net: str, rate: str) -> InvoiceLine:
    return InvoiceLine(
        description="x",
        quantity=Decimal("1"),
        unit_price=Decimal(net),
        net_amount=Decimal(net),
        vat_rate=Decimal(rate),
    )


BLOCK = Severity.BLOCKING
WARN = Severity.WARNING


def test_valid_invoice_has_no_problems() -> None:
    assert problems(run_checks(make_invoice(), make_context())) == []


# --- TOTALS


def test_totals_pass_within_tolerance() -> None:
    invoice = make_invoice(total_net=Decimal("150.02"), total_gross=Decimal("175.02"))
    assert problems(check_totals(invoice, make_context())) == []


def test_totals_fail_when_lines_do_not_sum_to_net() -> None:
    invoice = make_invoice(total_net=Decimal("150.03"), total_gross=Decimal("175.03"))
    assert problems(check_totals(invoice, make_context())) == [(CheckCode.TOTALS, BLOCK)]


def test_totals_fail_when_net_plus_vat_is_not_gross() -> None:
    invoice = make_invoice(total_gross=Decimal("180.00"))
    assert problems(check_totals(invoice, make_context())) == [(CheckCode.TOTALS, BLOCK)]


def test_totals_skip_when_amounts_missing() -> None:
    results = check_totals(make_invoice(total_net=None), make_context())
    assert problems(results) == []
    assert all(r.severity == Severity.INFO for r in results)


# --- VAT_CALC


def test_vat_calc_pass_with_two_rates() -> None:
    assert problems(check_vat_calc(make_invoice(), make_context())) == []


def test_vat_calc_rounds_per_rate_half_up() -> None:
    # 0.25 x 10% = 0.025 -> 0.03 with ROUND_HALF_UP (banker's rounding would give 0.02).
    invoice = make_invoice(lines=[line("0.25", "10")])
    assert expected_vat_by_rate(invoice) == {Decimal("10"): Decimal("0.03")}


def test_vat_calc_rounds_per_rate_not_per_line() -> None:
    # Three lines of 0.05 at 10%: per line 0.01 each (0.03), per rate 0.015 -> 0.02.
    invoice = make_invoice(lines=[line("0.05", "10")] * 3)
    assert expected_vat_by_rate(invoice) == {Decimal("10"): Decimal("0.02")}


def test_vat_calc_fail_when_vat_is_wrong() -> None:
    invoice = make_invoice(total_vat=Decimal("30.00"), total_gross=Decimal("180.00"))
    assert problems(check_vat_calc(invoice, make_context())) == [(CheckCode.VAT_CALC, BLOCK)]


# --- VAT_RATE


def test_vat_rate_pass_for_french_rates() -> None:
    invoice = make_invoice(lines=[line("1", r) for r in ("20", "10", "5.5", "2.1", "0")])
    assert problems(check_vat_rate(invoice, make_context())) == []


def test_vat_rate_pass_for_consistent_categories() -> None:
    lines = [
        line("100", "20").model_copy(update={"vat_category": VatCategory.STANDARD}),
        line("100", "0").model_copy(update={"vat_category": VatCategory.REVERSE_CHARGE}),
        line("100", "0").model_copy(update={"vat_category": VatCategory.EXEMPT}),
    ]
    assert problems(check_vat_rate(make_invoice(lines=lines), make_context())) == []


def test_vat_rate_fail_when_standard_category_has_zero_rate() -> None:
    lines = [line("100", "0").model_copy(update={"vat_category": VatCategory.STANDARD})]
    results = check_vat_rate(make_invoice(lines=lines), make_context())
    assert problems(results) == [(CheckCode.VAT_RATE, BLOCK)]


def test_vat_rate_fail_when_reverse_charge_has_a_rate() -> None:
    lines = [line("100", "20").model_copy(update={"vat_category": VatCategory.REVERSE_CHARGE})]
    results = check_vat_rate(make_invoice(lines=lines), make_context())
    assert problems(results) == [(CheckCode.VAT_RATE, BLOCK)]


def test_vat_rate_warns_for_unusual_rate() -> None:
    invoice = make_invoice(lines=[line("100", "19.6")])
    assert problems(check_vat_rate(invoice, make_context())) == [(CheckCode.VAT_RATE, WARN)]


# --- SIREN


def test_siren_pass() -> None:
    assert problems(check_siren(make_invoice(), make_context())) == []


def test_siren_fail_on_bad_luhn() -> None:
    invoice = make_invoice(supplier=supplier(siren="123456789", siret=None))
    assert problems(check_siren(invoice, make_context())) == [(CheckCode.SIREN, BLOCK)]


def test_siret_fail_on_bad_luhn() -> None:
    invoice = make_invoice(supplier=supplier(siret=SUPPLIER_SIREN + "00011"))
    assert problems(check_siren(invoice, make_context())) == [(CheckCode.SIREN, BLOCK)]


def test_siret_fail_when_it_does_not_start_with_siren() -> None:
    invoice = make_invoice(supplier=supplier(siret=CLIENT_SIREN + "00019"))
    results = check_siren(invoice, make_context())
    assert (CheckCode.SIREN, BLOCK) in problems(results)


def test_siren_accepts_spaces() -> None:
    invoice = make_invoice(supplier=supplier(siren="123 456 782"))
    assert problems(check_siren(invoice, make_context())) == []


# --- VAT_NUMBER


def test_vat_number_pass() -> None:
    assert problems(check_vat_number(make_invoice(), make_context())) == []


def test_vat_number_fail_on_wrong_key() -> None:
    good = french_vat_number(SUPPLIER_SIREN)
    bad_key = f"{(int(good[2:4]) + 1) % 97:02d}"
    invoice = make_invoice(supplier=supplier(vat_number=f"FR{bad_key}{SUPPLIER_SIREN}"))
    assert problems(check_vat_number(invoice, make_context())) == [(CheckCode.VAT_NUMBER, BLOCK)]


def test_vat_number_fail_when_siren_differs() -> None:
    invoice = make_invoice(supplier=supplier(vat_number=french_vat_number(CLIENT_SIREN)))
    assert problems(check_vat_number(invoice, make_context())) == [(CheckCode.VAT_NUMBER, BLOCK)]


def test_vat_number_fail_on_bad_format() -> None:
    invoice = make_invoice(supplier=supplier(vat_number="FR123"))
    assert problems(check_vat_number(invoice, make_context())) == [(CheckCode.VAT_NUMBER, BLOCK)]


def test_vat_number_foreign_is_info_only() -> None:
    invoice = make_invoice(supplier=supplier(vat_number="DE123456789"))
    results = check_vat_number(invoice, make_context())
    assert problems(results) == []
    assert results[0].severity == Severity.INFO


# --- MANDATORY


def test_mandatory_pass() -> None:
    assert problems(check_mandatory(make_invoice(), make_context())) == []


def test_mandatory_fail_lists_missing_fields() -> None:
    invoice = make_invoice(number=None, due_date=None)
    results = check_mandatory(invoice, make_context())
    # number is a tax mention (BOFiP), due_date a commercial one: two separate results.
    assert problems(results) == [(CheckCode.MANDATORY, BLOCK), (CheckCode.MANDATORY, BLOCK)]
    assert "tax mentions" in results[0].message and "number" in results[0].message
    assert "commercial mentions" in results[1].message and "due_date" in results[1].message


def test_mandatory_fail_on_missing_line_field() -> None:
    invoice = make_invoice(lines=[InvoiceLine(description="x", net_amount=Decimal("1"))])
    results = check_mandatory(invoice, make_context())
    assert "lines[1].vat_rate" in results[0].message


def test_mandatory_fail_when_no_lines() -> None:
    results = check_mandatory(make_invoice(lines=[]), make_context())
    assert "lines" in results[0].message


def test_mandatory_warns_when_buyer_siren_missing() -> None:
    buyer = make_invoice().buyer.model_copy(update={"siren": None})
    results = check_mandatory(make_invoice(buyer=buyer), make_context())
    assert problems(results) == [(CheckCode.MANDATORY, WARN)]


# --- DUPLICATE


def known(**overrides: object) -> KnownInvoice:
    data: dict[str, object] = {
        "document_hash": "other",
        "supplier_siren": SUPPLIER_SIREN,
        "number": "F-1",
        "total_gross": Decimal("175.00"),
    }
    data.update(overrides)
    return KnownInvoice(**data)  # type: ignore[arg-type]


def test_duplicate_pass_when_number_differs() -> None:
    context = make_context(known_invoices=(known(number="F-2"),))
    assert problems(check_duplicate(make_invoice(), context)) == []


def test_duplicate_pass_when_amount_differs() -> None:
    context = make_context(known_invoices=(known(total_gross=Decimal("175.01")),))
    assert problems(check_duplicate(make_invoice(), context)) == []


def test_duplicate_fail_on_same_supplier_number_amount() -> None:
    context = make_context(known_invoices=(known(),))
    assert problems(check_duplicate(make_invoice(), context)) == [(CheckCode.DUPLICATE, BLOCK)]


def test_duplicate_fail_on_same_hash() -> None:
    context = make_context(known_invoices=(known(document_hash="abc", number="other"),))
    invoice = make_invoice(document_hash="abc")
    assert problems(check_duplicate(invoice, context)) == [(CheckCode.DUPLICATE, BLOCK)]


# --- DATES


def test_dates_pass_when_issue_is_today() -> None:
    invoice = make_invoice(issue_date=date(2026, 11, 1), due_date=date(2026, 11, 1))
    assert problems(check_dates(invoice, make_context())) == []


def test_dates_fail_on_future_issue_date() -> None:
    invoice = make_invoice(issue_date=date(2026, 11, 2), due_date=date(2026, 12, 2))
    assert problems(check_dates(invoice, make_context())) == [(CheckCode.DATES, BLOCK)]


def test_dates_warn_when_due_before_issue() -> None:
    invoice = make_invoice(due_date=date(2026, 9, 30))
    assert problems(check_dates(invoice, make_context())) == [(CheckCode.DATES, WARN)]


# --- BUYER


def test_buyer_pass_on_matching_siren() -> None:
    assert problems(check_buyer(make_invoice(), make_context())) == []


def test_buyer_pass_on_matching_vat_when_no_siren() -> None:
    buyer = make_invoice().buyer.model_copy(update={"siren": None})
    assert problems(check_buyer(make_invoice(buyer=buyer), make_context())) == []


def test_buyer_fail_on_other_company() -> None:
    buyer = Party(name="Autre", siren=SUPPLIER_SIREN)
    results = check_buyer(make_invoice(buyer=buyer), make_context())
    assert problems(results) == [(CheckCode.BUYER, BLOCK)]


def test_buyer_warns_when_unidentifiable() -> None:
    results = check_buyer(make_invoice(buyer=Party(name="Client Test SAS")), make_context())
    assert problems(results) == [(CheckCode.BUYER, WARN)]


def test_buyer_skipped_without_client_file() -> None:
    results = check_buyer(make_invoice(), make_context(client=None))
    assert [r.severity for r in results] == [Severity.INFO]
