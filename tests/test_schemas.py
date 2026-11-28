from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas import Invoice, InvoiceLine


def test_money_accepts_strings_and_keeps_exact_decimal() -> None:
    invoice = Invoice.model_validate({"total_net": "0.10"})
    assert invoice.total_net == Decimal("0.10")


def test_float_money_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not float"):
        Invoice.model_validate({"total_net": 0.1})
    with pytest.raises(ValidationError, match="not float"):
        InvoiceLine.model_validate({"unit_price": 9.99})


def test_missing_fields_are_none() -> None:
    invoice = Invoice()
    assert invoice.number is None
    assert invoice.supplier.siren is None
    assert invoice.lines == []


def test_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        Invoice.model_validate({"numbr": "F-1"})
