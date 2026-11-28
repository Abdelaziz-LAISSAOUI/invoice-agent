"""Schema the model fills, and its conversion to `Invoice`.

The model returns numbers and dates as strings. Python converts them; a value that is
not a valid number or date makes the whole answer invalid (one retry, then review).
This keeps floats out and makes conversion errors explicit.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.schemas import Invoice, InvoiceLine, Party, VatCategory, VatSubtotal

CategoryCode = Literal["S", "Z", "E", "AE", "K", "G", "O"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExtractedParty(_Strict):
    name: str | None
    siren: str | None
    siret: str | None
    vat_number: str | None
    country: str | None
    address: str | None


class ExtractedLine(_Strict):
    description: str | None
    quantity: str | None
    unit_price: str | None
    net_amount: str | None
    vat_rate: str | None
    vat_category: CategoryCode | None


class ExtractedVatRow(_Strict):
    rate: str | None
    category: CategoryCode | None
    base: str | None
    vat: str | None


class ExtractedInvoice(_Strict):
    document_type: Literal["invoice", "credit_note", "other"]
    number: str | None
    issue_date: str | None
    due_date: str | None
    currency: str | None
    supplier: ExtractedParty
    buyer: ExtractedParty
    lines: list[ExtractedLine]
    vat_breakdown: list[ExtractedVatRow]
    total_net: str | None
    total_vat: str | None
    total_gross: str | None
    contains_instructions: bool


class ConversionError(ValueError):
    pass


def to_decimal(value: str | None, name: str) -> Decimal | None:
    if value is None or not value.strip():
        return None
    cleaned = "".join(value.split())  # drops spaces, including non-breaking ones
    if "," in cleaned and "." not in cleaned:
        cleaned = cleaned.replace(",", ".")  # tolerate a French decimal comma
    try:
        number = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ConversionError(f"{name}: {value!r} is not a number") from exc
    if not number.is_finite():
        raise ConversionError(f"{name}: {value!r} is not a finite number")
    return number


def to_date(value: str | None, name: str) -> date | None:
    if value is None or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ConversionError(f"{name}: {value!r} is not a YYYY-MM-DD date") from exc


def _clean_id(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = "".join(c for c in value if c.isalnum()).upper()
    return cleaned or None


def _party(p: ExtractedParty) -> Party:
    return Party(
        name=p.name or None,
        siren=_clean_id(p.siren),
        siret=_clean_id(p.siret),
        vat_number=_clean_id(p.vat_number),
        country=(p.country or "").upper() or None,
        address=p.address or None,
    )


def _category(code: str | None) -> VatCategory | None:
    return VatCategory(code) if code else None


def to_invoice(extracted: ExtractedInvoice) -> Invoice:
    return Invoice(
        number=extracted.number or None,
        issue_date=to_date(extracted.issue_date, "issue_date"),
        due_date=to_date(extracted.due_date, "due_date"),
        currency=(extracted.currency or "").upper() or None,
        supplier=_party(extracted.supplier),
        buyer=_party(extracted.buyer),
        lines=[
            InvoiceLine(
                description=line.description or None,
                quantity=to_decimal(line.quantity, f"lines[{i}].quantity"),
                unit_price=to_decimal(line.unit_price, f"lines[{i}].unit_price"),
                net_amount=to_decimal(line.net_amount, f"lines[{i}].net_amount"),
                vat_rate=to_decimal(line.vat_rate, f"lines[{i}].vat_rate"),
                vat_category=_category(line.vat_category),
            )
            for i, line in enumerate(extracted.lines, start=1)
        ],
        vat_breakdown=[
            VatSubtotal(
                rate=to_decimal(row.rate, "vat_breakdown.rate"),
                category=_category(row.category),
                base=to_decimal(row.base, "vat_breakdown.base"),
                vat=to_decimal(row.vat, "vat_breakdown.vat"),
            )
            for row in extracted.vat_breakdown
        ],
        total_net=to_decimal(extracted.total_net, "total_net"),
        total_vat=to_decimal(extracted.total_vat, "total_vat"),
        total_gross=to_decimal(extracted.total_gross, "total_gross"),
    )
