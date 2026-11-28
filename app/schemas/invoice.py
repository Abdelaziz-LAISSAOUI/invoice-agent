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


class VatCategory(StrEnum):
    """VAT category of a line, UNTDID 5305 codes as used by EN 16931 and Factur-X (BT-151).

    A 0 % rate alone is ambiguous: exempt, zero-rated, reverse charge and intra-EU supply
    are different treatments with different invoice mentions (BOI-TVA-DECLA-30-20-20-10
    §490 and §520) and different journal entries.
    """

    STANDARD = "S"  # standard or reduced rate (20, 10, 5.5, 2.1)
    ZERO_RATED = "Z"
    EXEMPT = "E"
    REVERSE_CHARGE = "AE"  # "Autoliquidation": the buyer owes the VAT
    INTRA_EU_SUPPLY = "K"  # intra-community supply, exempt in the seller's state
    EXPORT = "G"  # supply outside the EU
    OUT_OF_SCOPE = "O"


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
    vat_category: VatCategory | None = None

    _no_float = field_validator("quantity", "unit_price", "net_amount", "vat_rate", mode="before")(
        _reject_float
    )


class VatSubtotal(_Model):
    """One row of the invoice's VAT breakdown: the total HT and the VAT for one rate.

    BOI-TVA-DECLA-30-20-20-10 §300 (CGI ann. II art. 242 nonies A, I-11°) makes these
    per-rate totals a mandatory mention. Factur-X: BG-23.
    """

    rate: Decimal | None = None
    category: VatCategory | None = None
    base: Decimal | None = None
    vat: Decimal | None = None

    _no_float = field_validator("rate", "base", "vat", mode="before")(_reject_float)


class Invoice(_Model):
    number: str | None = None
    issue_date: date | None = None
    due_date: date | None = None
    currency: str | None = None
    supplier: Party = Field(default_factory=Party)
    buyer: Party = Field(default_factory=Party)
    lines: list[InvoiceLine] = Field(default_factory=list)
    vat_breakdown: list[VatSubtotal] = Field(default_factory=list)
    total_net: Decimal | None = None
    total_vat: Decimal | None = None
    total_gross: Decimal | None = None
    source_type: SourceType | None = None
    document_hash: str | None = Field(default=None, description="SHA-256 of the source file")

    _no_float = field_validator("total_net", "total_vat", "total_gross", mode="before")(
        _reject_float
    )
