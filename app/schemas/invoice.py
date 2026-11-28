"""Invoice data model.

Rules:
- Money is `Decimal`, never `float`. Floats are rejected at validation time.
- A missing field is `None`. Extractors must never guess a value.
"""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class SourceType(StrEnum):
    FACTURX = "facturx"
    TEXT_PDF = "text_pdf"
    SCAN = "scan"


def _reject_float(value: Any) -> Any:
    # A float such as 0.1 cannot be represented exactly; converting it to Decimal
    # silently keeps the binary error. Accept str, int or Decimal only.
    if isinstance(value, float):
        raise ValueError("money and rates must be given as str, int or Decimal, not float")
    return value


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Party(_Model):
    name: str | None = None
    siren: str | None = None
    siret: str | None = None
    vat_number: str | None = None
    country: str | None = None
    address: str | None = None


class InvoiceLine(_Model):
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    net_amount: Decimal | None = None
    vat_rate: Decimal | None = Field(default=None, description="Percent, e.g. 20 or 5.5")

    _no_float = field_validator("quantity", "unit_price", "net_amount", "vat_rate", mode="before")(
        _reject_float
    )


class Invoice(_Model):
    number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    supplier: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    lines: list[InvoiceLine] = Field(default_factory=list)
    total_net: Decimal | None = None
    total_vat: Decimal | None = None
    total_gross: Decimal | None = None
    source_type: SourceType | None = None
    document_hash: str | None = Field(default=None, description="SHA-256 of the source file")

    _no_float = field_validator("total_net", "total_vat", "total_gross", mode="before")(
        _reject_float
    )
