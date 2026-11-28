from decimal import Decimal

import pytest

from app.accounting.chart import load_chart
from app.accounting.entry import (
    OutOfScopeError,
    build_entry,
    vat_treatment,
)
from app.schemas import (
    EntryLine,
    Invoice,
    InvoiceLine,
    Party,
    VatCategory,
    VatSubtotal,
    VatTreatment,
)
from tests.factories import make_invoice

CHART = load_chart()


def totals(entry_lines: list[EntryLine]) -> tuple[Decimal, Decimal]:
    zero = Decimal(0)
    return sum((e.debit for e in entry_lines), zero), sum((e.credit for e in entry_lines), zero)


def test_chart_has_the_starting_subset() -> None:
    for number in [
        "401",
        "4452",
        "44562",
        "44566",
        "6061",
        "6063",
        "6064",
        "607",
        "613",
        "615",
        "616",
        "6226",
        "6251",
        "6256",
        "6257",
        "626",
        "627",
        "2183",
    ]:
        assert CHART.get(number) is not None, number


def test_search_accounts_by_keyword() -> None:
    assert CHART.search("abonnement internet fibre")[0].number == "626"
    assert CHART.search("papier ramette bureau")[0].number == "6064"


def test_domestic_entry_balances_exactly() -> None:
    invoice = make_invoice()  # 100 at 20% + 50 at 10%
    built = build_entry(invoice, ["6064", "6226"], CHART)
    assert built.treatment == VatTreatment.DOMESTIC
    debit, credit = totals(built.lines)
    assert debit == credit == Decimal("175.00")
    by_account = {e.account: (e.debit, e.credit) for e in built.lines}
    assert by_account["6064"] == (Decimal("100.00"), Decimal("0.00"))
    assert by_account["6226"] == (Decimal("50.00"), Decimal("0.00"))
    assert by_account["44566"] == (Decimal("25.00"), Decimal("0.00"))
    assert by_account["401"] == (Decimal("0.00"), Decimal("175.00"))


def test_same_account_lines_are_grouped() -> None:
    built = build_entry(make_invoice(), ["6064", "6064"], CHART)
    assert [e.account for e in built.lines] == ["6064", "44566", "401"]


def test_unknown_account_is_refused() -> None:
    with pytest.raises(OutOfScopeError, match="not an expense account"):
        build_entry(make_invoice(), ["6064", "9999"], CHART)


def test_vat_account_cannot_be_chosen_as_expense() -> None:
    with pytest.raises(OutOfScopeError):
        build_entry(make_invoice(), ["44566", "6064"], CHART)


def test_fixed_asset_goes_to_review() -> None:
    with pytest.raises(OutOfScopeError, match="fixed asset"):
        build_entry(make_invoice(), ["2183", "6064"], CHART)


def test_passenger_transport_vat_is_not_deducted() -> None:
    with pytest.raises(OutOfScopeError, match="BOI-TVA-DED-30-30-30"):
        build_entry(make_invoice(), ["6251", "6251"], CHART)


def test_foreign_currency_goes_to_review() -> None:
    with pytest.raises(OutOfScopeError, match="currency"):
        build_entry(make_invoice(currency="USD"), ["6064", "6226"], CHART)


def test_inconsistent_totals_do_not_produce_an_entry() -> None:
    # Lines sum to 150 but gross says 180: the entry cannot balance.
    invoice = make_invoice(total_gross=Decimal("180.00"))
    with pytest.raises(Exception, match="debit"):
        build_entry(invoice, ["6064", "6226"], CHART)


def intra_eu_invoice() -> Invoice:
    line = InvoiceLine(
        description="Traduction",
        quantity=Decimal("1"),
        unit_price=Decimal("420.00"),
        net_amount=Decimal("420.00"),
        vat_rate=Decimal("0"),
        vat_category=VatCategory.REVERSE_CHARGE,
    )
    return make_invoice(
        supplier=Party(name="Weber GmbH", country="DE", vat_number="DE123456789"),
        lines=[line],
        vat_breakdown=[
            VatSubtotal(
                rate=Decimal("0"),
                category=VatCategory.REVERSE_CHARGE,
                base=Decimal("420.00"),
                vat=Decimal("0.00"),
            )
        ],
        total_net=Decimal("420.00"),
        total_vat=Decimal("0.00"),
        total_gross=Decimal("420.00"),
    )


def test_intra_eu_reverse_charge_books_due_and_deductible_vat() -> None:
    invoice = intra_eu_invoice()
    assert vat_treatment(invoice) == VatTreatment.INTRA_EU_REVERSE_CHARGE
    built = build_entry(invoice, ["6226"], CHART)
    by_account = {e.account: (e.debit, e.credit) for e in built.lines}
    assert by_account["6226"] == (Decimal("420.00"), Decimal("0.00"))
    assert by_account["44566"] == (Decimal("84.00"), Decimal("0.00"))
    assert by_account["4452"] == (Decimal("0.00"), Decimal("84.00"))
    assert by_account["401"] == (Decimal("0.00"), Decimal("420.00"))
    assert totals(built.lines)[0] == totals(built.lines)[1]


def test_zero_rate_from_french_supplier_is_unsupported() -> None:
    line = (
        make_invoice()
        .lines[0]
        .model_copy(update={"vat_rate": Decimal("0"), "vat_category": VatCategory.EXEMPT})
    )
    invoice = make_invoice(lines=[line])
    assert vat_treatment(invoice) == VatTreatment.UNSUPPORTED


def test_reverse_charge_from_non_eu_country_is_unsupported() -> None:
    invoice = intra_eu_invoice().model_copy(update={"supplier": Party(name="US Inc", country="US")})
    assert vat_treatment(invoice) == VatTreatment.UNSUPPORTED
