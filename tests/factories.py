"""Small builders for valid invoices used across tests."""

from datetime import date
from decimal import Decimal

from app.schemas import Invoice, InvoiceLine, Party, VatCategory, VatSubtotal
from app.validation import CheckContext, ClientCompany
from app.validation.identifiers import french_vat_number

# Luhn-valid numbers made up for tests.
SUPPLIER_SIREN = "123456782"
CLIENT_SIREN = "987654324"
TODAY = date(2026, 11, 1)

CLIENT = ClientCompany(
    name="Client Test SAS", siren=CLIENT_SIREN, vat_number=french_vat_number(CLIENT_SIREN)
)


def make_invoice(**overrides: object) -> Invoice:
    """100.00 at 20% + 50.00 at 10% = 150.00 net, 25.00 VAT, 175.00 gross."""
    data: dict[str, object] = {
        "number": "F-1",
        "issue_date": date(2026, 10, 1),
        "due_date": date(2026, 10, 31),
        "currency": "EUR",
        "supplier": Party(
            name="Fournisseur Test SARL",
            siren=SUPPLIER_SIREN,
            siret=SUPPLIER_SIREN + "00010",
            vat_number=french_vat_number(SUPPLIER_SIREN),
            country="FR",
            address="1 rue A, 75001 Paris",
        ),
        "buyer": Party(
            name=CLIENT.name,
            siren=CLIENT_SIREN,
            vat_number=CLIENT.vat_number,
            country="FR",
            address="2 rue B, 69001 Lyon",
        ),
        "lines": [
            InvoiceLine(
                description="Article",
                quantity=Decimal("2"),
                unit_price=Decimal("50.00"),
                net_amount=Decimal("100.00"),
                vat_rate=Decimal("20"),
                vat_category=VatCategory.STANDARD,
            ),
            InvoiceLine(
                description="Service",
                quantity=Decimal("1"),
                unit_price=Decimal("50.00"),
                net_amount=Decimal("50.00"),
                vat_rate=Decimal("10"),
                vat_category=VatCategory.STANDARD,
            ),
        ],
        "vat_breakdown": [
            VatSubtotal(
                rate=Decimal("10"),
                category=VatCategory.STANDARD,
                base=Decimal("50.00"),
                vat=Decimal("5.00"),
            ),
            VatSubtotal(
                rate=Decimal("20"),
                category=VatCategory.STANDARD,
                base=Decimal("100.00"),
                vat=Decimal("20.00"),
            ),
        ],
        "total_net": Decimal("150.00"),
        "total_vat": Decimal("25.00"),
        "total_gross": Decimal("175.00"),
    }
    data.update(overrides)
    return Invoice.model_validate(data)


def make_context(**overrides: object) -> CheckContext:
    data: dict[str, object] = {"today": TODAY, "client": CLIENT, "known_invoices": ()}
    data.update(overrides)
    return CheckContext(**data)  # type: ignore[arg-type]
